from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from pytest_mock import MockerFixture

from apm.constants import ApmCacheType
from apm.core.discover.base import TopoHandler
from apm.core.discover.cached_mixin import CachedDiscoverMixin
from apm.core.discover.endpoint import EndpointDiscover
from apm.core.discover.host import HostDiscover
from apm.core.discover.instance import InstanceDiscover
from apm.core.discover.log.service import ServiceDiscover as LogDiscover
from apm.core.discover.node import NodeDiscover
from apm.core.discover.relation import RelationDiscover
from apm.core.discover.remote_service_relation import RemoteServiceRelationDiscover
from apm.core.discover.root_endpoint import RootEndpointDiscover
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.core.handlers.query.span_query import SpanQuery
from apm.models import (
    ApmApplication,
    ApmTopoDiscoverRule,
    Endpoint,
    HostInstance,
    RemoteServiceRelation,
    RootEndpoint,
    TopoInstance,
    TopoNode,
    TopoRelation,
    TraceDataSource,
)
from apm.resources import (
    QueryRemoteServiceRelationResource,
    QueryTopoInstanceResource,
    QueryTopoNodeResource,
    QueryTopoRelationResource,
)
from bkmonitor.data_source.data_source import (
    BkApmTraceDataSource,
    LogSearchLogDataSource,
    LogSearchTimeSeriesDataSource,
)
from apm.tests.test_service_heartbeat import datasource, make_node
from apm.tests.test_toponode_discover import build_other_span_without_platform, build_rules
from bkmonitor.data_source.unify_query.builder import QueryConfigBuilder, UnifyQuerySet
from bkmonitor.data_source.unify_query.query import UnifyQuery
from bkmonitor.data_source.utils.query import BaseQuery
from constants.apm import SpanKind
from constants.data_source import DataSourceLabel, DataTypeLabel
from metadata.models import ESStorage


pytestmark = pytest.mark.django_db(databases="__all__")


@pytest.fixture(autouse=True)
def isolate_discovery_checkpoint():
    cache = ApmCacheHandler()
    key = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, 2, "app")
    cache.redis_client.delete(key)
    yield
    cache.redis_client.delete(key)


def test_log_query_uses_index_set_collapse_and_descending_time() -> None:
    with mock.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[]) as query:
        LogDiscover(datasource()).discover(100, 200)
    assert query.call_count == 2
    for call, field in zip(query.call_args_list, ["resource.service.name", "resource.server"]):
        body = call.kwargs["query_body"]
        assert (body["bk_biz_id"], body["start_time"], body["end_time"]) == (2, 100000, 200000)
        config = body["query_configs"][0]
        assert config["table"] == "123"
        assert config["index_set_id"] == 123
        assert config["distinct"] == field
        assert config["time_field"] == "time"
        assert body["order_by"] == ["-time"]
        assert body["limit"] == BaseQuery.QUERY_MAX_LIMIT


def test_span_group_query_preserves_complete_records_and_existing_guards() -> None:
    span = {"span_id": "last", "end_time": 190000000, "attributes": {"db.system": "mysql"}}
    query = SpanQuery([])
    guarded = (
        QueryConfigBuilder((DataTypeLabel.LOG, DataSourceLabel.BK_APM)).table("2_trace.app").filter(app_name__eq="app")
    )
    with (
        mock.patch.object(query, "build_queries", return_value=[guarded]),
        mock.patch.object(query, "get_qs", return_value=UnifyQuerySet().scope(2).start_time(100000).end_time(200000)),
        mock.patch("bkmonitor.data_source.unify_query.builder.QueryHelper.query", return_value=[span]) as request,
    ):
        assert query.query_group_list(100, 200, "resource.service.name") == [span]
    body = request.call_args.kwargs["query_body"]
    config = body["query_configs"][0]
    assert config["distinct"] == "resource.service.name"
    assert body["order_by"] == ["-end_time"]
    assert config["select"] == []
    assert "app_name" in str(config["filter_dict"])


@pytest.mark.parametrize("failure", [None, "query"])
def test_trace_fallback_discovers_sparse_service_before_heartbeat(failure: str | None) -> None:
    handler = object.__new__(TopoHandler)
    handler.task_id = None
    handler.bk_biz_id = 2
    handler.app_name = "app"
    last_span = {"resource": {"service.name": "sparse"}, "end_time": 190000000, "kind": 2, "attributes": {"a": "b"}}
    old = make_node("old", heartbeat={"trace": {"last_data_at": 80, "checked_at": 90}})

    def discover(spans: list[dict[str, Any]], template: list[Any], is_fallback: bool = False) -> bool:
        assert spans == [last_span]
        make_node("sparse", source=["trace"])
        return True

    with (
        mock.patch.object(handler, "list_trace_ids", return_value=(page for page in ())),
        mock.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[]),
        mock.patch.object(TopoHandler, "_trace_target", new_callable=mock.PropertyMock, return_value=SimpleNamespace()),
        mock.patch("apm.core.discover.base.SpanQuery") as query,
        mock.patch.object(handler, "_discover_spans", side_effect=discover),
    ):
        query.QUERY_MAX_LIMIT = 10000
        query.return_value.query_group_list.side_effect = RuntimeError("query failed") if failure == "query" else None
        query.return_value.query_group_list.return_value = [last_span]
        if failure:
            with pytest.raises(RuntimeError):
                handler.discover()
            assert not TopoNode.objects.filter(topo_key="sparse").exists()
        else:
            handler.discover()
            assert TopoNode.objects.get(topo_key="sparse").heartbeat["trace"]["last_data_at"] == 190
        call = query.return_value.query_group_list.call_args
        assert call.args[1] - call.args[0] == 3600
    old.refresh_from_db()
    assert old.heartbeat == {"trace": {"last_data_at": 80, "checked_at": 90}}


def test_log_discovery_consumes_flat_uq_records_and_sends_collapse() -> None:
    with (
        mock.patch.object(UnifyQuery, "use_unify_query", return_value=True),
        mock.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw",
            side_effect=[
                {"list": [{"resource.service.name": "demo", "time": 150000}]},
                {"list": [{"resource.server": "demo", "time": 180000}]},
            ],
        ) as request,
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service"}),
    ):
        LogDiscover(datasource()).discover(100, 200)
    assert TopoNode.objects.get(topo_key="demo").heartbeat["log"]["last_data_at"] == 180
    for call, field in zip(request.call_args_list, ["resource.service.name", "resource.server"]):
        params = call.kwargs
        assert params["limit"] == 10000
        assert params["order_by"] == ["-time"]
        assert params["query_list"][0]["collapse"] == {"field": field}
        assert params["query_list"][0]["table_id"] == "bklog_index_set_123"


def test_log_second_uq_failure_does_not_publish_first_field() -> None:
    old = make_node(heartbeat={"log": {"last_data_at": 80, "checked_at": 90}})
    with (
        mock.patch.object(UnifyQuery, "use_unify_query", return_value=True),
        mock.patch(
            "bkmonitor.data_source.unify_query.query.api.unify_query.query_raw",
            side_effect=[
                {"list": [{"resource.service.name": "new", "time": 150000}]},
                RuntimeError("query failed"),
            ],
        ),
        pytest.raises(RuntimeError),
    ):
        LogDiscover(datasource()).discover(100, 200)
    old.refresh_from_db()
    assert old.heartbeat == {"log": {"last_data_at": 80, "checked_at": 90}}
    assert TopoNode.objects.count() == 1


def test_disabled_profiling_keeps_existing_nodes(settings) -> None:
    settings.USE_TZ = False
    app = ApmApplication.objects.create(bk_biz_id=2, app_name="app", is_enabled_profiling=True)
    for name, source in [("profile", ["profiling"]), ("log", ["log"]), ("mixed", ["profiling", "log"]), ("old", [])]:
        make_node(name, source=source)
    resource = QueryTopoNodeResource()
    params = {"bk_biz_id": 2, "app_name": "app"}
    assert {node["topo_key"] for node in resource.perform_request(params)} == {"profile", "log", "mixed", "old"}
    app.is_enabled_profiling = False
    app.save(update_fields=["is_enabled_profiling"])
    assert {node["topo_key"] for node in resource.perform_request(params)} == {"profile", "log", "mixed", "old"}
    assert len(resource.perform_request({**params, "topo_key": "profile"})) == 1
    assert TopoNode.objects.filter(topo_key="profile").exists()


@pytest.mark.parametrize("raw_time", [150000, "150000"])
def test_log_numeric_milliseconds_convert_to_seconds(raw_time: Any) -> None:
    with (
        mock.patch(
            "bkmonitor.data_source.unify_query.builder.QueryHelper.query",
            side_effect=[[{"resource": {"service.name": "demo"}, "time": raw_time}], []],
        ),
        mock.patch.object(TopoNode, "get_empty_extra_data", return_value={"kind": "service"}),
    ):
        LogDiscover(datasource()).discover(100, 200)
    assert TopoNode.objects.get(topo_key="demo").heartbeat["log"]["last_data_at"] == 150


@pytest.mark.parametrize("existing_source", [None, "profiling"])
def test_fallback_real_node_creation_survives_relation_failure(existing_source: str | None, settings) -> None:
    settings.USE_TZ = False
    handler = object.__new__(TopoHandler)
    handler.task_id = None
    handler.bk_biz_id = 2
    handler.app_name = "app"
    raw = build_other_span_without_platform()
    raw.update({f"resource.{key}": value for key, value in raw.pop("resource").items()})
    span = BkApmTraceDataSource(bk_biz_id=2, table="2_trace.app").process_unify_query_log([raw])[0]
    name = span["resource"]["service.name"]
    if existing_source:
        make_node(name, source=[existing_source])

    with (
        mock.patch.object(handler, "list_trace_ids", return_value=(page for page in ())),
        mock.patch(
            "apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[NodeDiscover, RelationDiscover]
        ),
        mock.patch.object(TopoHandler, "_trace_target", new_callable=mock.PropertyMock, return_value=SimpleNamespace()),
        mock.patch("apm.core.discover.base.SpanQuery") as query,
        mock.patch.object(ApmTopoDiscoverRule, "get_application_rule", return_value=build_rules()),
        mock.patch.object(NodeDiscover, "clear_expired"),
        mock.patch.object(RelationDiscover, "get_remain_data", return_value={}),
        mock.patch.object(RelationDiscover, "discover", side_effect=RuntimeError("relation unavailable")),
    ):
        query.QUERY_MAX_LIMIT = 10000
        query.return_value.query_group_list.return_value = [span]
        # 节点仍可写入，但关系发现失败不能报告整轮成功。
        assert handler.discover() is False
    node = TopoNode.objects.get(bk_biz_id=2, app_name="app", topo_key=name)
    assert node.source == ([existing_source, "trace"] if existing_source else ["trace"])
    assert node.heartbeat["trace"]["last_data_at"] == span["end_time"] // 1000000


def test_log_default_count_and_collapse_keep_existing_routing(settings) -> None:
    ordinary = LogSearchLogDataSource(bk_biz_id=2, table="123", index_set_id=123)
    collapsed = LogSearchLogDataSource(bk_biz_id=2, table="123", index_set_id=123, distinct="resource.service.name")
    assert ordinary.metrics == [{"field": "_index", "method": "COUNT"}]
    assert not collapsed.metrics
    settings.LOG_UNIFY_QUERY_BLACK_BIZ_LIST_ENV = [2]
    with mock.patch.object(LogSearchTimeSeriesDataSource, "LOG_UNIFY_QUERY_BLACK_BIZ_LIST", None):
        assert ordinary.switch_unify_query(2) is False
        assert collapsed.switch_unify_query(2) is False


@pytest.fixture
def trace_discovery(mocker: MockerFixture, settings: Any) -> tuple[TopoHandler, mock.MagicMock]:
    settings.USE_TZ = False
    ApmApplication.objects.create(bk_biz_id=2, app_name="app")
    TraceDataSource.objects.create(bk_biz_id=2, app_name="app", result_table_id="2_trace.app")
    ESStorage.objects.create(table_id="2_trace.app", storage_cluster_id=1, retention=7)
    handler = TopoHandler(2, "app")
    mocker.patch("apm.core.discover.base.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch.object(ApmTopoDiscoverRule, "get_application_rule", return_value=build_rules())
    mocker.patch.object(HostDiscover, "list_bk_cloud_id", return_value={})
    # 只隔离原有清理逻辑的时区差异，节点写入、快照读取和缓存刷新均走真实实现。
    mocker.patch.object(CachedDiscoverMixin, "_instance_clear_expired", side_effect=lambda instances: ([], instances))
    query_class = mocker.patch("apm.core.discover.base.SpanQuery")
    query_class.QUERY_MAX_LIMIT = 10000
    query = query_class.return_value
    return handler, query


def build_trace_span(
    service_name: str,
    trace_id: str,
    span_id: str,
    parent_span_id: str,
    span_name: str,
    start_time: int,
    end_time: int,
    kind: int = SpanKind.SPAN_KIND_SERVER,
) -> dict[str, Any]:
    span = build_other_span_without_platform()
    span.update(
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=parent_span_id,
        span_name=span_name,
        start_time=start_time,
        end_time=end_time,
        elapsed_time=end_time - start_time,
        kind=kind,
    )
    span["resource"].update(
        {"service.name": service_name, "bk.instance.id": f"java:{service_name}:", "net.host.ip": "127.0.0.1"}
    )
    span["attributes"] = {"http.method": "GET"}
    return span


def test_fallback_reuses_objects_created_in_regular_round(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture
) -> None:
    handler, query = trace_discovery
    root = build_trace_span("front", "trace", "root", "", "GET /entry", 100000000, 150000000)
    client = build_trace_span(
        "front", "trace", "client", "root", "GET /catalog", 110000000, 190000000, SpanKind.SPAN_KIND_CLIENT
    )
    client["attributes"]["peer.service"] = "catalog"
    server = build_trace_span("back", "trace", "server", "client", "GET /catalog", 120000000, 180000000)
    mocker.patch.object(handler, "list_trace_ids", return_value=(page for page in (["trace"],)))
    mocker.patch.object(handler, "iter_span_batches", return_value=(batch for batch in ([root, client, server],)))
    expected_counts = {
        TopoNode: 3,
        Endpoint: 4,
        HostInstance: 2,
        TopoInstance: 2,
        TopoRelation: 2,
        RemoteServiceRelation: 1,
        RootEndpoint: 1,
    }
    discovered_ids: dict[type, set[int]] = {}

    def last_spans(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        for model, count in expected_counts.items():
            assert model.objects.count() == count
            ids = set(model.objects.values_list("id", flat=True))
            discovered_ids.setdefault(model, ids)
            assert ids == discovered_ids[model]
        return [client, server]

    query.query_group_list.side_effect = last_spans
    for _ in range(2):
        assert handler.discover() is True
        for model, ids in discovered_ids.items():
            assert set(model.objects.values_list("id", flat=True)) == ids
    instances = QueryTopoInstanceResource().perform_request(
        {
            "bk_biz_id": 2,
            "app_name": "app",
            "service_name": [],
            "fields": ["id", "topo_node_key", "instance_id"],
        }
    )
    assert instances["total"] == 2
    assert {item["id"] for item in instances["data"]} == discovered_ids[TopoInstance]
    assert TopoNode.objects.get(topo_key="front").heartbeat["trace"]["last_data_at"] == 190
    assert TopoNode.objects.get(topo_key="back").heartbeat["trace"]["last_data_at"] == 180


def test_fallback_does_not_promote_downstream_endpoint_to_root(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture
) -> None:
    handler, query = trace_discovery
    root_old = build_trace_span("front", "old", "root-old", "", "GET /entry", 100000000, 150000000)
    downstream = build_trace_span("back", "old", "downstream", "root-old", "GET /downstream", 110000000, 130000000)
    root_new = build_trace_span("front", "new", "root-new", "", "GET /new-entry", 180000000, 190000000)
    mocker.patch.object(handler, "list_trace_ids", return_value=(page for page in (["old", "new"],)))
    mocker.patch.object(
        handler, "iter_span_batches", return_value=(batch for batch in ([root_old, downstream, root_new],))
    )
    query.query_group_list.return_value = [root_new, downstream]

    assert handler.discover() is True
    assert set(RootEndpoint.objects.values_list("service_name", "endpoint_name")) == {
        ("front", "GET /entry"),
        ("front", "GET /new-entry"),
    }
    assert RootEndpoint.objects.count() == 2
    assert TopoNode.objects.get(topo_key="back").heartbeat["trace"]["last_data_at"] == 130


def test_fallback_discovers_sparse_service_without_inventing_root(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture
) -> None:
    handler, query = trace_discovery
    downstream = build_trace_span("back", "trace", "downstream", "upstream", "GET /downstream", 110000000, 130000000)
    mocker.patch.object(handler, "list_trace_ids", return_value=(page for page in ()))
    query.query_group_list.return_value = [downstream]

    assert handler.discover() is True
    node = TopoNode.objects.get(topo_key="back")
    assert node.source == ["trace"]
    assert node.heartbeat["trace"]["last_data_at"] == 130
    assert Endpoint.objects.filter(service_name="back", endpoint_name="GET /downstream").count() == 1
    assert TopoInstance.objects.filter(topo_node_key="back").count() == 1
    assert HostInstance.objects.filter(topo_node_key="back").count() == 1
    assert not RootEndpoint.objects.exists()


@pytest.mark.parametrize("initial_node", [False, True])
def test_relation_resolves_node_metadata_after_scanning_page(initial_node, trace_discovery, mocker):
    make_node("target", app_name="other", extra_data={"category": "unrelated"})
    node = make_node("target", extra_data={"category": "other"}) if initial_node else None
    discoverer = RelationDiscover(2, "app")
    spans = [build_trace_span("target", "trace", f"span-{i}", "", "query", 100, 110) for i in range(3)]
    for span, system in zip(spans, ["redis", "mysql", "redis"]):
        span["attributes"] = {"db.system": system}
    original = discoverer.find_relation_by_single_span

    def observe(*args):
        result = original(*args)
        if args[2] is spans[0]:
            if node is None:
                make_node("target", extra_data={"kind": "service", "category": "rpc"})
            else:
                node.extra_data = {"kind": "service", "category": "rpc"}
                node.save(update_fields=["extra_data"])
        return result

    mocker.patch.object(discoverer, "find_relation_by_single_span", side_effect=observe)
    lookup = mocker.spy(TopoNode.objects, "filter")
    discoverer.discover(spans, {})
    lookup.assert_called_once_with(bk_biz_id=2, app_name="app", topo_key="target")
    assert set(TopoRelation.objects.values_list("from_topo_key", "to_topo_key_category")) == {
        ("target-redis", "rpc"),
        ("target-mysql", "rpc"),
    }

    mocker.stop(lookup)
    TopoNode.objects.filter(bk_biz_id=2, app_name="app", topo_key="target").delete()
    discoverer.discover(spans[1:], discoverer.get_remain_data())
    assert set(TopoRelation.objects.values_list("from_topo_key", "to_topo_key_category")) == {
        ("target-redis", "rpc"),
        ("target-mysql", "rpc"),
        ("target-redis", "http"),
        ("target-mysql", "http"),
    }


def test_async_and_single_span_relations_share_target_lookup(trace_discovery, mocker):
    make_node("queue", extra_data={"kind": "service", "category": "rpc"})
    producer = build_trace_span("queue", "mq", "producer", "", "send", 100, 105, SpanKind.SPAN_KIND_PRODUCER)
    consumer = build_trace_span("queue", "mq", "consumer", "producer", "recv", 102, 110, SpanKind.SPAN_KIND_CONSUMER)
    for span in [producer, consumer]:
        span["attributes"] = {"messaging.system": "kafka", "messaging.destination": "jobs"}
    lookup = mocker.spy(TopoNode.objects, "filter")
    RelationDiscover(2, "app").discover([producer, consumer], {})
    lookup.assert_called_once_with(bk_biz_id=2, app_name="app", topo_key="queue")
    assert (
        TopoRelation.objects.filter(
            from_topo_key="queue-kafka",
            to_topo_key="queue",
            kind=TopoRelation.RELATION_KIND_ASYNC,
            to_topo_key_kind="service",
            to_topo_key_category="rpc",
        ).count()
        == 1
    )


def test_repeated_pages_preserve_all_discovery_objects_without_duplicate_creation(trace_discovery, mocker):
    from apm.core.discover.endpoint import EndpointDiscover
    from apm.core.discover.instance import InstanceDiscover
    from apm.core.discover.remote_service_relation import RemoteServiceRelationDiscover
    from apm.core.discover.root_endpoint import RootEndpointDiscover

    handler, query = trace_discovery
    discovers = [
        EndpointDiscover,
        InstanceDiscover,
        HostDiscover,
        RelationDiscover,
        RemoteServiceRelationDiscover,
        RootEndpointDiscover,
    ]
    root = build_trace_span("front", "http", "root", "", "GET /entry", 100000000, 150000000)
    client = build_trace_span("front", "http", "client", "root", "GET /catalog", 110000000, 140000000, 3)
    client["attributes"]["peer.service"] = "catalog"
    server = build_trace_span("back", "http", "server", "client", "GET /catalog", 120000000, 130000000)
    producer = build_trace_span("producer", "queue", "produce", "", "send", 110000000, 130000000, 4)
    consumer = build_trace_span("consumer", "queue", "consume", "produce", "receive", 120000000, 150000000, 5)
    for span in [producer, consumer]:
        span["attributes"] = {"messaging.system": "kafka", "messaging.destination": "events"}
    internal = build_trace_span("internal", "internal", "inner", "", "work", 100000000, 130000000, 1)
    spans = [root, client, server, producer, consumer, internal]
    sparse = build_trace_span("sparse", "sparse", "leaf", "absent", "GET /sparse", 100000000, 130000000)
    query.query_group_list.return_value = [client, server, sparse, internal]
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[NodeDiscover, *discovers])
    list_ids = mocker.patch.object(handler, "list_trace_ids")
    fetch = mocker.patch.object(handler, "iter_span_batches")
    snapshots = []
    cache = ApmCacheHandler()
    for page_count in [1, 3]:
        for model in [TopoNode, *(cls.model for cls in discovers)]:
            model.objects.filter(bk_biz_id=2, app_name="app").delete()
        for cls in discovers:
            cache.redis_client.delete(cache.get_cache_key(cls._get_cache_type(), 2, "app"))
        list_ids.return_value = ([f"page-{i}"] for i in range(page_count))
        fetch.side_effect = lambda *_args, _n=page_count, **_kwargs: (
            batch for batch in (spans * (3 if _n == 1 else 1),)
        )
        assert handler.discover() is True
        snapshot = {}
        for cls in discovers:
            objects = list(cls.model.objects.filter(bk_biz_id=2, app_name="app"))
            keys = {cls._to_found_key(cls.build_instance_data(obj)) for obj in objects}
            assert len(objects) == len(keys), cls.__name__
            assert keys, cls.__name__
            snapshot[cls.__name__] = keys
        snapshot["NodeDiscover"] = set(TopoNode.objects.values_list("topo_key", flat=True))
        assert {"front", "back", "producer", "consumer", "internal", "sparse"} <= snapshot["NodeDiscover"]
        assert TopoRelation.objects.filter(kind=TopoRelation.RELATION_KIND_ASYNC).exists()
        assert not RootEndpoint.objects.filter(service_name="sparse").exists()
        snapshots.append(snapshot)
    assert snapshots[0] == snapshots[1]


def _patch_all_rules(mocker: MockerFixture) -> None:
    all_rules = build_rules()
    mocker.patch.object(
        ApmTopoDiscoverRule,
        "get_application_rule",
        side_effect=lambda _biz, _app, _type="category": (
            all_rules if _type == "all" else [rule for rule in all_rules if rule.type == _type]
        ),
    )


@contextmanager
def _clean_apm_cache(cache_type: str):
    cache = ApmCacheHandler()
    cache_key = cache.get_cache_key(cache_type, 2, "app")
    cache.redis_client.delete(cache_key)
    try:
        yield
    finally:
        cache.redis_client.delete(cache_key)


def test_uq_regular_discovery_end_to_end_restores_projected_spans_for_all_discoverers(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture, settings: Any
) -> None:
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    handler, query = trace_discovery
    query.query_group_list.return_value = []
    _patch_all_rules(mocker)
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch(
        "apm.core.discover.base.DiscoverContainer.list_discovers",
        return_value=[
            NodeDiscover,
            EndpointDiscover,
            InstanceDiscover,
            HostDiscover,
            RelationDiscover,
            RemoteServiceRelationDiscover,
            RootEndpointDiscover,
        ],
    )

    # 模拟 UQ 打平返回：span-health 无任何 attributes.* 命中，用于验证空 attributes 补齐避免 EndpointDiscover KeyError。
    flat_rows: list[dict[str, Any]] = [
        {
            "trace_id": "trace-1",
            "span_id": "span-root",
            "parent_span_id": "",
            "span_name": "GET /entry",
            "start_time": 100_000_000,
            "end_time": 150_000_000,
            "elapsed_time": 50_000_000,
            "kind": SpanKind.SPAN_KIND_SERVER,
            "status.code": 0,
            "resource.service.name": "collector",
            "resource.bk.instance.id": "python:collector:127.0.0.1:8080",
            "resource.net.host.ip": "127.0.0.1",
            "resource.telemetry.sdk.name": "opentelemetry",
            "resource.telemetry.sdk.version": "1.24.0",
            "resource.telemetry.sdk.language": "python",
            "attributes.http.method": "GET",
            "attributes.gen_ai.operation.name": "chat",
        },
        {
            "trace_id": "trace-1",
            "span_id": "span-health",
            "parent_span_id": "span-root",
            "span_name": "/healthz",
            "start_time": 105_000_000,
            "end_time": 106_000_000,
            "elapsed_time": 1_000_000,
            "kind": SpanKind.SPAN_KIND_SERVER,
            "status.code": 0,
            "resource.service.name": "collector",
            "resource.bk.instance.id": "python:collector:127.0.0.1:8080",
            "resource.net.host.ip": "127.0.0.1",
        },
        {
            "trace_id": "trace-1",
            "span_id": "span-client",
            "parent_span_id": "span-root",
            "span_name": "GET /query",
            "start_time": 110_000_000,
            "end_time": 140_000_000,
            "elapsed_time": 30_000_000,
            "kind": SpanKind.SPAN_KIND_CLIENT,
            "status.code": 0,
            "resource.service.name": "collector",
            "resource.bk.instance.id": "python:collector:127.0.0.1:8080",
            "resource.net.host.ip": "127.0.0.1",
            "attributes.http.method": "GET",
            "attributes.peer.service": "remote-catalog",
        },
        {
            "trace_id": "trace-1",
            "span_id": "span-server",
            "parent_span_id": "span-client",
            "span_name": "GET /query",
            "start_time": 120_000_000,
            "end_time": 135_000_000,
            "elapsed_time": 15_000_000,
            "kind": SpanKind.SPAN_KIND_SERVER,
            "status.code": 0,
            "resource.service.name": "query",
            "resource.bk.instance.id": "go:query:127.0.0.2:8080",
            "resource.net.host.ip": "127.0.0.2",
            "attributes.http.method": "GET",
        },
    ]
    query_scroll = mocker.patch(
        "core.drf_resource.api.unify_query.query_raw_with_scroll",
        side_effect=[
            {"list": [{"trace_id": "trace-1"}], "total": 1, "done": True},
            *([{"list": [], "total": 0, "done": True}] * (TopoHandler.TRACE_ID_SCAN_SLICES - 1)),
        ],
    )
    query_raw = mocker.patch(
        "core.drf_resource.api.unify_query.query_raw",
        return_value={"list": flat_rows, "total": len(flat_rows)},
    )

    assert handler.discover() is True
    assert query_scroll.call_count == TopoHandler.TRACE_ID_SCAN_SLICES
    query_raw.assert_called_once()
    assert set(TopoNode.objects.values_list("topo_key", flat=True)) == {"collector", "query", "http:remote-catalog"}
    assert TopoNode.objects.get(topo_key="collector").extra_data["llm"]["product"] == "default"
    assert Endpoint.objects.filter(service_name="collector", endpoint_name="/healthz").exists()
    assert RootEndpoint.objects.filter(service_name="collector", endpoint_name="GET /entry").exists()
    assert HostInstance.objects.filter(topo_node_key="collector", ip="127.0.0.1").exists()
    assert TopoInstance.objects.filter(topo_node_key="query").exists()
    assert TopoRelation.objects.filter(from_topo_key="collector", to_topo_key="query").exists()
    assert RemoteServiceRelation.objects.filter(
        topo_node_key="http:remote-catalog", from_endpoint_name="GET /entry"
    ).exists()


def test_black_biz_es_fallback_pads_empty_attributes_for_endpoint_discover(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture, settings: Any
) -> None:
    handler, query = trace_discovery
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [handler.bk_biz_id]
    query.query_group_list.return_value = []
    _patch_all_rules(mocker)
    mocker.patch(
        "apm.core.discover.base.DiscoverContainer.list_discovers",
        return_value=[NodeDiscover, EndpointDiscover, RootEndpointDiscover],
    )

    es_calls = 0

    def query_es(_connection: Any, table_id: str, query_body: dict[str, Any]) -> dict[str, Any]:
        nonlocal es_calls
        es_calls += 1
        assert table_id == handler.datasource.result_table_id
        if query_body["_source"] == ["trace_id"]:
            hits = [{"_source": {"trace_id": "trace-es-empty-attr"}}] if es_calls == 1 else []
            return {"hits": {"total": len(hits), "hits": hits}}

        assert "attributes" not in query_body["_source"]
        assert "attributes.http.method" in query_body["_source"]
        must_filters = query_body["query"]["bool"]["filter"]["bool"]["must"]
        assert any(
            "range" in item and item["range"].get("end_time", {}).get("lt", 0) >= 1_000_000_000_000_000
            for item in must_filters
        )
        # 模拟 ES _source 过滤未命中任何投影 attributes.* 子键时不返回顶层 attributes。
        return {
            "hits": {
                "total": 1,
                "hits": [
                    {
                        "_source": {
                            "trace_id": "trace-es-empty-attr",
                            "span_id": "span-es-1",
                            "parent_span_id": "",
                            "span_name": "/es-healthz",
                            "start_time": 100_000_000,
                            "end_time": 120_000_000,
                            "elapsed_time": 20_000_000,
                            "kind": SpanKind.SPAN_KIND_SERVER,
                            "status": {"code": 0},
                            "resource": {
                                "service.name": "es-collector",
                                "bk.instance.id": "python:es-collector:127.0.0.1:8080",
                                "net.host.ip": "127.0.0.1",
                            },
                        }
                    }
                ],
            }
        }

    query_scroll = mocker.patch("core.drf_resource.api.unify_query.query_raw_with_scroll")
    query_raw = mocker.patch("core.drf_resource.api.unify_query.query_raw")
    mocker.patch(
        "bkmonitor.data_source.backends.elastic_search.connection.DatabaseConnection.execute",
        autospec=True,
        side_effect=query_es,
    )

    assert handler.discover() is True
    query_scroll.assert_not_called()
    query_raw.assert_not_called()
    assert es_calls == TopoHandler.TRACE_ID_SCAN_SLICES + 1
    assert Endpoint.objects.filter(service_name="es-collector", endpoint_name="/es-healthz").exists()
    assert RootEndpoint.objects.filter(service_name="es-collector", endpoint_name="/es-healthz").exists()


def test_discover_shares_single_rule_snapshot_between_projection_and_discoverers(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture, settings: Any
) -> None:
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    handler, query = trace_discovery
    custom_rules = build_rules()
    for rule in custom_rules:
        if rule.category_id == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP:
            rule.endpoint_key = "attributes.custom.route"

    rule_calls: list[str] = []

    def load_rules(_biz: int, _app: str, _type: str = "category") -> list[ApmTopoDiscoverRule]:
        rule_calls.append(_type)
        # 禁止同一轮内二次读取或读取不同 _type 缓存。
        assert len(rule_calls) == 1
        assert _type == "all"
        return custom_rules

    mocker.patch.object(ApmTopoDiscoverRule, "get_application_rule", side_effect=load_rules)
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch(
        "apm.core.discover.base.DiscoverContainer.list_discovers",
        return_value=[NodeDiscover, EndpointDiscover, RootEndpointDiscover],
    )

    fallback_span = build_trace_span("sparse", "trace-fb", "span-fb", "", "GET /ignored", 110_000_000, 120_000_000)
    fallback_span["attributes"]["custom.route"] = "/fallback-custom"
    query.query_group_list.return_value = [fallback_span]

    raw_span: dict[str, Any] = {
        "trace_id": "trace-custom",
        "span_id": "span-custom",
        "parent_span_id": "",
        "span_name": "GET /ignored",
        "start_time": 100_000_000,
        "end_time": 150_000_000,
        "elapsed_time": 50_000_000,
        "kind": SpanKind.SPAN_KIND_SERVER,
        "status.code": 0,
        "resource.service.name": "collector",
        "resource.bk.instance.id": "python:collector:127.0.0.1:8080",
        "resource.net.host.ip": "127.0.0.1",
        "resource.unused.blob": "drop-me",
        "attributes.http.method": "GET",
        "attributes.custom.route": "/custom",
        "attributes.unused.blob": "drop-me",
    }

    def query_scroll(**_kwargs: Any) -> dict[str, Any]:
        return {"list": [{"trace_id": "trace-custom"}], "total": 1, "done": True}

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        query_item = kwargs["query_list"][0]
        keep_columns = set(query_item["keep_columns"])
        assert "resource" not in keep_columns
        assert "resource.unused.blob" not in keep_columns
        assert "attributes.unused.blob" not in keep_columns
        projected_row = {key: value for key, value in raw_span.items() if key in keep_columns}
        return {"list": [projected_row], "total": 1}

    mocker.patch("core.drf_resource.api.unify_query.query_raw_with_scroll", side_effect=query_scroll)
    mocker.patch("core.drf_resource.api.unify_query.query_raw", side_effect=query_raw)

    assert handler.discover() is True
    assert rule_calls == ["all"]
    assert Endpoint.objects.filter(service_name="collector", endpoint_name="/custom").exists()
    assert RootEndpoint.objects.filter(service_name="collector", endpoint_name="/custom").exists()
    assert Endpoint.objects.filter(service_name="sparse", endpoint_name="/fallback-custom").exists()


@pytest.mark.parametrize("use_es_fallback", [False, True])
@pytest.mark.parametrize("child_first", [True, False])
def test_heavy_trace_same_start_time_parent_child_truncation_selects_root_entry_on_uq_and_es_fallback(
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
    mocker: MockerFixture,
    settings: Any,
    use_es_fallback: bool,
    child_first: bool,
) -> None:
    """重 Trace 截断前按 (trace_id, start_time, -elapsed_time, span_id) 全局排序，同起点父子 SERVER 不因输入顺序误选子请求。"""
    handler, query = trace_discovery
    query.query_group_list.return_value = []
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [handler.bk_biz_id] if use_es_fallback else []
    _patch_all_rules(mocker)
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 10)
    mocker.patch(
        "apm.core.discover.base.DiscoverContainer.list_discovers",
        return_value=[RootEndpointDiscover],
    )

    internal_spans: list[dict[str, Any]] = [
        {
            "trace_id": "trace-heavy-entry",
            "span_id": f"span-internal-{idx:02d}",
            "parent_span_id": "",
            "span_name": f"internal-{idx}",
            "start_time": 100_000_000 + idx,
            "end_time": 100_100_000 + idx,
            "elapsed_time": 100_000,
            "kind": SpanKind.SPAN_KIND_INTERNAL,
            "resource": {"service.name": "collector"},
        }
        for idx in range(9)
    ]
    parent_server: dict[str, Any] = {
        "trace_id": "trace-heavy-entry",
        "span_id": "span-z-entry",
        "parent_span_id": "",
        "span_name": "/entry",
        "start_time": 200_000_000,
        "end_time": 250_000_000,
        "elapsed_time": 50_000_000,
        "kind": SpanKind.SPAN_KIND_SERVER,
        "resource": {"service.name": "collector"},
    }
    child_server: dict[str, Any] = {
        "trace_id": "trace-heavy-entry",
        "span_id": "span-a-inner",
        "parent_span_id": "span-z-entry",
        "span_name": "/inner",
        "start_time": 200_000_000,
        "end_time": 210_000_000,
        "elapsed_time": 10_000_000,
        "kind": SpanKind.SPAN_KIND_SERVER,
        "resource": {"service.name": "collector"},
    }
    same_start_servers = [child_server, parent_server] if child_first else [parent_server, child_server]
    storage_docs: list[dict[str, Any]] = [*internal_spans, *same_start_servers]

    if use_es_fallback:
        es_calls = 0

        def query_es(_connection: Any, table_id: str, query_body: dict[str, Any]) -> dict[str, Any]:
            nonlocal es_calls
            es_calls += 1
            assert table_id == handler.datasource.result_table_id
            if query_body["_source"] == ["trace_id"]:
                hits = [{"_source": {"trace_id": "trace-heavy-entry"}}] if es_calls == 1 else []
                return {"hits": {"total": len(hits), "hits": hits}}

            assert query_body["sort"] == [
                {"trace_id": "asc"},
                {"start_time": "asc"},
                {"elapsed_time": "desc"},
                {"span_id": "asc"},
            ]
            ordered = sorted(
                storage_docs,
                key=lambda doc: (doc["trace_id"], doc["start_time"], -doc["elapsed_time"], doc["span_id"]),
            )[: query_body["size"]]
            return {"hits": {"total": len(storage_docs), "hits": [{"_source": doc} for doc in ordered]}}

        mocker.patch(
            "bkmonitor.data_source.backends.elastic_search.connection.DatabaseConnection.execute",
            autospec=True,
            side_effect=query_es,
        )
    else:
        mocker.patch(
            "core.drf_resource.api.unify_query.query_raw_with_scroll",
            side_effect=[
                {"list": [{"trace_id": "trace-heavy-entry"}], "total": 1, "done": True},
                *([{"list": [], "total": 0, "done": True}] * (TopoHandler.TRACE_ID_SCAN_SLICES - 1)),
            ],
        )

        def query_raw(**kwargs: Any) -> dict[str, Any]:
            assert kwargs["order_by"] == ["trace_id", "start_time", "-elapsed_time", "span_id"]
            ordered = sorted(
                storage_docs,
                key=lambda doc: (doc["trace_id"], doc["start_time"], -doc["elapsed_time"], doc["span_id"]),
            )[: kwargs["limit"]]
            flat_rows = [
                {
                    **{k: v for k, v in doc.items() if k != "resource"},
                    "resource.service.name": doc["resource"]["service.name"],
                }
                for doc in ordered
            ]
            return {"list": flat_rows, "total": len(storage_docs)}

        mocker.patch("core.drf_resource.api.unify_query.query_raw", side_effect=query_raw)

    assert handler.discover() is True
    assert list(RootEndpoint.objects.values_list("service_name", "endpoint_name")) == [("collector", "/entry")]


def test_endpoint_instance_and_root_endpoint_dedup_updated_instances_by_business_key(
    trace_discovery: tuple[TopoHandler, mock.MagicMock], mocker: MockerFixture
) -> None:
    """同一批次多条 Span 命中同一业务键时，Endpoint、Instance、RootEndpoint 更新列表按业务键去重。"""
    _patch_all_rules(mocker)
    spans = [
        build_trace_span("collector", f"trace-{idx}", f"span-{idx}", "", "GET /items", 100_000 + idx, 150_000 + idx)
        for idx in range(5)
    ]

    for discover_cls in (EndpointDiscover, InstanceDiscover, RootEndpointDiscover):
        discoverer = discover_cls(2, "app")
        remain_data = discoverer.get_remain_data()
        discoverer.discover(spans, remain_data)
        assert len(remain_data) == 1

        spy = mocker.spy(discoverer, "handle_cache_refresh_after_create")
        discoverer.discover(spans, remain_data)
        assert len(spy.call_args.kwargs["updated_instances"]) == 1
        assert spy.call_args.kwargs["created_db_instances"] == []


def _stub_node_discovery_uq(
    handler: TopoHandler,
    mocker: MockerFixture,
    trace_id_pages: list[list[str]],
    spans: list[dict[str, Any]],
) -> mock.MagicMock:
    handler.TRACE_ID_SCAN_SLICES = 1
    _patch_all_rules(mocker)
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[NodeDiscover])
    scroll_responses = [
        {"list": [{"trace_id": tid} for tid in page], "total": len(page), "done": idx == len(trace_id_pages) - 1}
        for idx, page in enumerate(trace_id_pages)
    ]
    mocker.patch("core.drf_resource.api.unify_query.query_raw_with_scroll", side_effect=scroll_responses)

    flat_rows: list[dict[str, Any]] = []
    for span in spans:
        row = {k: v for k, v in span.items() if k not in ("resource", "attributes", "status")}
        row.update({f"resource.{k}": v for k, v in span.get("resource", {}).items()})
        row.update({f"attributes.{k}": v for k, v in span.get("attributes", {}).items()})
        flat_rows.append(row)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        query_cfg = kwargs["query_list"][0]
        keep_columns = set(query_cfg["keep_columns"])
        assert "end_time" in keep_columns
        target_tids = set(
            next(c["value"] for c in query_cfg["conditions"]["field_list"] if c["field_name"] == "trace_id")
        )
        ordered = sorted(
            (row for row in flat_rows if row["trace_id"] in target_tids),
            key=lambda row: (row["trace_id"], row["start_time"], -row["elapsed_time"], row["span_id"]),
        )
        return {"list": [{k: v for k, v in row.items() if k in keep_columns} for row in ordered], "total": len(ordered)}

    return mocker.patch("core.drf_resource.api.unify_query.query_raw", side_effect=query_raw)


@pytest.mark.parametrize("initial_category", [None, "other", "rpc"])
@pytest.mark.parametrize("http_has_smaller_trace_id", [True, False])
def test_discover_node_category_invariant_to_swapped_trace_ids_in_same_batch(
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
    mocker: MockerFixture,
    settings: Any,
    initial_category: str | None,
    http_has_smaller_trace_id: bool,
) -> None:
    """同一服务较早结束的 HTTP SERVER 与较晚结束的未分类 CLIENT 同批回查（且兜底返回该 CLIENT）时，交换 Trace ID 均落为 http/GET。"""
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    handler, query = trace_discovery
    if initial_category is not None:
        pred = "grpc" if initial_category == "rpc" else None
        extra = {"category": initial_category, "kind": "service", "predicate_value": pred, "service_language": "java"}
        make_node("order-svc", extra_data=extra, source=["trace"])

    http_tid, other_tid = ("trace-a", "trace-b") if http_has_smaller_trace_id else ("trace-b", "trace-a")
    http_span = build_trace_span("order-svc", http_tid, "span-http", "", "GET /orders", 100_000_000, 150_000_000)
    other_client = build_trace_span(
        "order-svc", other_tid, "span-other", "", "tcp.dial", 160_000_000, 200_000_000, SpanKind.SPAN_KIND_CLIENT
    )
    other_client["attributes"] = {}
    query_raw = _stub_node_discovery_uq(handler, mocker, [["trace-a", "trace-b"]], [http_span, other_client])
    query.query_group_list.return_value = [other_client]

    assert handler.discover() is True
    query_raw.assert_called_once()
    node = TopoNode.objects.get(bk_biz_id=2, app_name="app", topo_key="order-svc")
    assert node.extra_data["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP
    assert node.extra_data["predicate_value"] == "GET"


@pytest.mark.parametrize("http_batch_first", [True, False])
def test_discover_node_category_across_streamed_batches_semantics(
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
    mocker: MockerFixture,
    settings: Any,
    http_batch_first: bool,
) -> None:
    """真实分页跨批交付：http 与未分类 CLIENT 分两批交付时，任一批次顺序均收敛为 http/GET。"""
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    handler, query = trace_discovery
    http_span = build_trace_span("cross-other-svc", "t-batch-a", "s-1", "", "GET /a", 100_000_000, 150_000_000)
    other_client = build_trace_span(
        "cross-other-svc", "t-batch-b", "s-2", "", "tcp.dial", 160_000_000, 200_000_000, SpanKind.SPAN_KIND_CLIENT
    )
    other_client["attributes"] = {}

    pages = [["t-batch-a"], ["t-batch-b"]] if http_batch_first else [["t-batch-b"], ["t-batch-a"]]
    query_raw = _stub_node_discovery_uq(handler, mocker, pages, [http_span, other_client])
    query.query_group_list.return_value = [other_client]

    assert handler.discover() is True
    assert query_raw.call_count == 2
    other_node = TopoNode.objects.get(bk_biz_id=2, app_name="app", topo_key="cross-other-svc")
    assert other_node.extra_data["category"] == ApmTopoDiscoverRule.APM_TOPO_CATEGORY_HTTP
    assert other_node.extra_data["predicate_value"] == "GET"


@pytest.mark.parametrize(
    "case_name",
    ["same_span_id_foreign_after", "same_span_id_foreign_before", "distinct_foreign_span_id"],
)
def test_remote_service_relation_isolates_parent_span_by_trace_id(
    case_name: str,
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
    mocker: MockerFixture,
) -> None:
    _patch_all_rules(mocker)

    trace_a = "d3100000000000000000000000000000"
    trace_b = "d3110000000000000000000000000004"
    root_a = build_trace_span(
        "collector", trace_a, "0000000000000001", "", "GET /api/v1/traces", 100_000_000, 150_000_000
    )
    peer_a = build_trace_span(
        "collector",
        trace_a,
        "0000000000000002",
        "0000000000000001",
        "GET /api/v1/spans",
        110_000_000,
        140_000_000,
        SpanKind.SPAN_KIND_CLIENT,
    )
    peer_a["attributes"]["peer.service"] = "remote-storage"
    foreign_b = build_trace_span(
        "llm-worker", trace_b, "0000000000000001", "", "model.generate", 100_000_000, 150_000_000
    )
    foreign_b["attributes"] = {"langfuse.observation.type": "GENERATION"}

    cases: dict[str, list[dict[str, Any]]] = {
        "same_span_id_foreign_after": [root_a, peer_a, foreign_b],
        "same_span_id_foreign_before": [foreign_b, root_a, peer_a],
        "distinct_foreign_span_id": [root_a, peer_a, {**foreign_b, "span_id": "0000000000000009"}],
    }
    with _clean_apm_cache(ApmCacheType.REMOTE_SERVICE_RELATION):
        RemoteServiceRelationDiscover(2, "app").discover(cases[case_name], {})
        expected = [("http:remote-storage", "GET /api/v1/traces", "http")]
        assert (
            list(
                RemoteServiceRelation.objects.filter(bk_biz_id=2, app_name="app").values_list(
                    "topo_node_key", "from_endpoint_name", "category"
                )
            )
            == expected
        )
        rpc_items = QueryRemoteServiceRelationResource().perform_request(
            {"bk_biz_id": 2, "app_name": "app", "topo_node_key": "http:remote-storage"}
        )
        assert [(item["topo_node_key"], item["from_endpoint_name"], item["category"]) for item in rpc_items] == expected


def test_remote_service_relation_preserves_colliding_peers_and_rejects_cross_trace_or_empty_trace(
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
) -> None:
    trace_a = "trace-a"
    trace_b = "trace-b"
    trace_c = "trace-c"

    root_a = build_trace_span(
        "service-a", trace_a, "0000000000000001", "", "GET /api/v1/ingest", 100_000_000, 150_000_000
    )
    peer_a_1 = build_trace_span(
        "service-a", trace_a, "0000000000000002", "0000000000000001", "GET /api/v1/index", 110_000_000, 130_000_000, 3
    )
    peer_a_1["attributes"]["peer.service"] = "remote-index"
    # 同 Trace 异常重复 span_id 的 peer Span 也应各自保留，不被后写覆盖。
    peer_a_dup_id = build_trace_span(
        "service-a", trace_a, "0000000000000002", "0000000000000001", "GET /api/v1/meta", 115_000_000, 135_000_000, 3
    )
    peer_a_dup_id["attributes"]["peer.service"] = "remote-meta"

    root_b = build_trace_span(
        "service-b", trace_b, "0000000000000001", "", "POST /api/v1/export", 100_000_000, 150_000_000
    )
    root_b["attributes"] = {"rpc.system": "grpc"}
    peer_b = build_trace_span(
        "service-b", trace_b, "0000000000000002", "0000000000000001", "POST /api/v1/sink", 110_000_000, 130_000_000, 3
    )
    peer_b["attributes"]["peer.service"] = "remote-sink"

    # Trace C 缺失父 Span，即使 Trace A/B 有同名 span_id=0000000000000001 也不得跨 Trace 补父节点。
    orphan_peer_c = build_trace_span(
        "service-c", trace_c, "0000000000000002", "0000000000000001", "GET /api/v1/orphan", 110_000_000, 130_000_000, 3
    )
    orphan_peer_c["attributes"]["peer.service"] = "remote-orphan"

    # 缺失/空 trace_id 的非 peer 与 peer Span 不得通过 ("", span_id) 误绑定。
    empty_trace_root = build_trace_span("service-empty", "", "shared-empty", "", "GET /empty", 100_000_000, 150_000_000)
    empty_trace_peer = build_trace_span(
        "service-empty", "", "peer-empty", "shared-empty", "GET /empty-peer", 110_000_000, 130_000_000, 3
    )
    empty_trace_peer["attributes"]["peer.service"] = "remote-empty"

    with _clean_apm_cache(ApmCacheType.REMOTE_SERVICE_RELATION):
        RemoteServiceRelationDiscover(2, "app").discover(
            [root_a, peer_a_1, peer_a_dup_id, root_b, peer_b, orphan_peer_c, empty_trace_root, empty_trace_peer], {}
        )
        assert set(
            RemoteServiceRelation.objects.filter(bk_biz_id=2, app_name="app").values_list(
                "topo_node_key", "from_endpoint_name", "category"
            )
        ) == {
            ("http:remote-index", "GET /api/v1/ingest", "http"),
            ("http:remote-meta", "GET /api/v1/ingest", "http"),
            ("http:remote-sink", "POST /api/v1/export", "rpc"),
        }


def test_relation_discover_isolates_sync_and_async_edges_by_trace_id(
    trace_discovery: tuple[TopoHandler, mock.MagicMock],
) -> None:
    # 同步调用：Trace A 与 Trace B 的 CLIENT/SERVER 共享相同 span_id/parent_span_id，必须各自独立成边。
    client_a = build_trace_span(
        "service-a", "trace-a", "0000000000000001", "", "GET /a", 100_000_000, 150_000_000, SpanKind.SPAN_KIND_CLIENT
    )
    server_a = build_trace_span(
        "callee-a", "trace-a", "0000000000000002", "0000000000000001", "GET /a", 110_000_000, 140_000_000
    )
    client_b = build_trace_span(
        "service-b", "trace-b", "0000000000000001", "", "GET /b", 100_000_000, 150_000_000, SpanKind.SPAN_KIND_CLIENT
    )
    server_b = build_trace_span(
        "callee-b", "trace-b", "0000000000000002", "0000000000000001", "GET /b", 110_000_000, 140_000_000
    )
    # Trace C 仅含孤儿 SERVER，即使 parent_span_id 与 Trace A/B 相同，也不得跨 Trace 挂边。
    orphan_server_c = build_trace_span(
        "callee-orphan", "trace-c", "0000000000000003", "0000000000000001", "GET /c", 110_000_000, 140_000_000
    )
    # 异步调用：Trace D 的 PRODUCER 与 Trace E 的 CONSUMER 共享 span_id/parent_span_id，不得跨 Trace 串边。
    producer_d = build_trace_span(
        "mq-pub", "trace-d", "0000000000000010", "", "send", 100_000_000, 120_000_000, SpanKind.SPAN_KIND_PRODUCER
    )
    producer_d["attributes"] = {"messaging.system": "kafka", "messaging.destination": "span-events"}
    consumer_e = build_trace_span(
        "mq-sub-other",
        "trace-e",
        "0000000000000011",
        "0000000000000010",
        "recv",
        105_000_000,
        130_000_000,
        SpanKind.SPAN_KIND_CONSUMER,
    )
    consumer_e["attributes"] = {"messaging.system": "kafka", "messaging.destination": "span-events"}
    # 空 trace_id 的 CLIENT/SERVER 不得通过 ("", span_id) 误绑定。
    empty_client = build_trace_span(
        "empty-from", "", "shared-empty", "", "GET /empty", 100_000_000, 120_000_000, SpanKind.SPAN_KIND_CLIENT
    )
    empty_server = build_trace_span(
        "empty-to", "", "child-empty", "shared-empty", "GET /empty", 105_000_000, 115_000_000
    )

    with _clean_apm_cache(ApmCacheType.RELATION):
        RelationDiscover(2, "app").discover(
            [
                client_a,
                server_a,
                client_b,
                server_b,
                orphan_server_c,
                producer_d,
                consumer_e,
                empty_client,
                empty_server,
            ],
            {},
        )
        expected_edges = {
            ("service-a", "callee-a", TopoRelation.RELATION_KIND_SYNC),
            ("service-b", "callee-b", TopoRelation.RELATION_KIND_SYNC),
            ("mq-pub", "mq-pub-kafka", TopoRelation.RELATION_KIND_ASYNC),
            ("mq-sub-other-kafka", "mq-sub-other", TopoRelation.RELATION_KIND_ASYNC),
        }
        assert (
            set(
                TopoRelation.objects.filter(bk_biz_id=2, app_name="app").values_list(
                    "from_topo_key", "to_topo_key", "kind"
                )
            )
            == expected_edges
        )
        rpc_items = QueryTopoRelationResource().perform_request({"bk_biz_id": 2, "app_name": "app"})
        assert {(item["from_topo_key"], item["to_topo_key"], item["kind"]) for item in rpc_items} == expected_edges

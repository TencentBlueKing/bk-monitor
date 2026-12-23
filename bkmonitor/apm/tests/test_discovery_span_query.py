import logging
from collections import Counter
from contextlib import closing
from datetime import datetime as real_datetime
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
import requests

from apm import constants as apm_constants
from apm.constants import ApmCacheType
from apm.core.discover.base import SpanFetchStats, TopoHandler, TracePageStats
from apm.core.discover.root_endpoint import RootEndpointDiscover
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.models import ApmTopoDiscoverRule, RootEndpoint
from core.errors.api import BKAPIError

WINDOW_END_S = 1_796_028_006
WINDOW_END_US = WINDOW_END_S * 1_000_000
EXCLUSIVE_TABLE = "2_bkapm.trace_demo"
SHARED_TABLE = "apm_global.shared_trace_0002"
QUERY_RAW_TARGET = "core.drf_resource.api.unify_query.query_raw"
QUERY_RAW_SCROLL_TARGET = "core.drf_resource.api.unify_query.query_raw_with_scroll"


def make_rule(
    predicate_key: str = "",
    instance_key: str = "",
    endpoint_key: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        predicate_key=predicate_key,
        instance_key=instance_key,
        endpoint_key=endpoint_key,
    )


def make_raw_response(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "list": rows,
        "total": len(rows),
    }


def make_scroll_response(
    rows: list[dict[str, Any]],
    *,
    done: bool = False,
    result_table_id: list[str] | None = None,
    status: dict[str, str] | None = None,
) -> dict[str, Any]:
    response: dict[str, Any] = {
        "list": rows,
        "total": len(rows),
        "done": done,
        "result_table_id": [EXCLUSIVE_TABLE] if result_table_id is None else result_table_id,
    }
    if status is not None:
        response["status"] = status
    return response


def make_flat_span(
    trace_id: str,
    span_id: str,
    *,
    service_name: str = "collector",
    kind: int = 2,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": "",
        "kind": kind,
        "span_name": "GET /healthz",
        "start_time": WINDOW_END_US - 20_000,
        "end_time": WINDOW_END_US - 10_000,
        "elapsed_time": 10_000,
        "resource.service.name": service_name,
        "__index": "v2_2_bkapm_trace_demo_20261202_0",
        "__doc_id": f"doc-{span_id}",
        "_time": WINDOW_END_US - 10_000,
    }
    if extra:
        row.update(extra)
    return row


def extract_trace_ids(kwargs: dict[str, Any]) -> list[str]:
    return next(
        cond["value"]
        for cond in kwargs["query_list"][0]["conditions"]["field_list"]
        if cond["field_name"] == "trace_id"
    )


@pytest.fixture
def handler(mocker, settings) -> TopoHandler:
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = []
    instance = object.__new__(TopoHandler)
    instance.bk_biz_id = 2
    instance.app_name = "demo"
    instance.task_id = "task-1"
    instance.datasource = SimpleNamespace(result_table_id=EXCLUSIVE_TABLE, retention=7)
    instance.TRACE_ID_SCAN_SLICES = 1
    mocker.patch("apm.core.discover.base.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch("bkmonitor.data_source.unify_query.query.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch.object(ApmTopoDiscoverRule, "get_application_rule", return_value=[])
    return instance


@pytest.fixture
def discover_env(mocker) -> SimpleNamespace:
    dt_clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    dt_clock.now.return_value = real_datetime.fromtimestamp(10_000)
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=redis_client)
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[])
    span_query_cls = mocker.patch("apm.core.discover.base.SpanQuery")
    span_query_cls.QUERY_MAX_LIMIT = 10000
    span_query_cls.return_value.query_group_list.return_value = []
    heartbeat = mocker.patch("apm.core.discover.base.TopoNode.touch_heartbeat", return_value=True)
    return SimpleNamespace(redis_client=redis_client, span_query_cls=span_query_cls, heartbeat=heartbeat)


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("processing_s,budget_exhausted", [(60, False), (598, True)])
def test_list_trace_ids_uses_query_builder_is_scroll_doc_order_and_done_contract(
    handler: TopoHandler, mocker, shared: bool, processing_s: int, budget_exhausted: bool
) -> None:
    table_id = SHARED_TABLE if shared else EXCLUSIVE_TABLE
    handler.datasource.result_table_id = table_id
    mocker.patch.object(handler, "TRACE_ID_SCAN_PAGE_SIZE", 2)
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.time.side_effect = lambda: WINDOW_END_S + int(elapsed)
    clock.monotonic.side_effect = lambda: elapsed

    responses = [
        # 首页短页 (len < limit) 但 done=False，不能按 len < limit 提前退出，且 sample_sent=False 应先产出一批样本。
        make_scroll_response([{"trace_id": "trace-a"}], done=False),
        make_scroll_response([{"trace_id": "trace-b"}], done=False),
        make_scroll_response([], done=True),
    ]
    call_index = 0

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, call_index
        assert kwargs["start_time"] == str(WINDOW_END_S - TopoHandler.TRACE_ID_LOOKBACK_SECONDS)
        assert kwargs["end_time"] == str(WINDOW_END_S)
        assert kwargs["order_by"] == ["_doc"]
        assert kwargs["limit"] == 2
        assert kwargs["_from"] == 0
        assert kwargs["space_uid"] == "bkcc__2"
        if call_index == 0:
            assert kwargs["clear_cache"] is True
        else:
            assert "clear_cache" not in kwargs
        query_item = kwargs["query_list"][0]
        assert query_item["data_source"] == "bkapm"
        assert query_item["table_id"] == table_id
        assert "collapse" not in query_item or not query_item["collapse"]
        assert query_item["keep_columns"] == ["trace_id"]
        field_list = query_item["conditions"]["field_list"]
        assert {"field_name": "trace_id", "value": [""], "op": "existed"} in field_list
        if shared:
            assert {"field_name": "bk_biz_id", "value": ["2"], "op": "eq"} in field_list
            assert {"field_name": "app_name", "value": ["demo"], "op": "eq"} in field_list
        else:
            assert len(field_list) == 1
        response = responses[call_index]
        call_index += 1
        elapsed += 2.0
        return response

    query_raw = mocker.patch(QUERY_RAW_TARGET)
    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    stats = TracePageStats()
    with closing(handler.list_trace_ids(stats, end_time=WINDOW_END_S)) as pages:
        assert next(pages) == ["trace-a"]
        elapsed += processing_s
        assert list(pages) == ([] if budget_exhausted else [["trace-b"]])

    query_raw.assert_not_called()
    assert stats == TracePageStats(
        requests=1 if budget_exhausted else 3,
        query_duration_s=2.0 if budget_exhausted else 6.0,
        scanned_hits=1 if budget_exhausted else 2,
        budget_exhausted=budget_exhausted,
        limit_reached=False,
    )


def test_list_trace_ids_continues_on_empty_retry_page_until_done_is_true(handler: TopoHandler, mocker) -> None:
    # UQ raw_with_scroll 分片瞬时报错重试期间会返回 list=[], done=False；严禁把空页误判为读完。
    query_scroll = mocker.patch(
        QUERY_RAW_SCROLL_TARGET,
        side_effect=[
            make_scroll_response([], done=False),
            make_scroll_response([], done=False),
            make_scroll_response([{"trace_id": "recovered-a"}, {"trace_id": "recovered-b"}], done=False),
            make_scroll_response([], done=True),
        ],
    )
    stats = TracePageStats()

    batches = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S))

    assert batches == [["recovered-a", "recovered-b"]]
    assert query_scroll.call_count == 4
    assert query_scroll.call_args_list[0].kwargs["clear_cache"] is True
    assert all("clear_cache" not in call.kwargs for call in query_scroll.call_args_list[1:])
    assert stats.requests == 4
    assert stats.scanned_hits == 2
    assert stats.budget_exhausted is False


def test_trace_scan_stops_after_ten_empty_retry_pages(handler: TopoHandler, mocker) -> None:
    query_scroll = mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=[make_scroll_response([]) for _ in range(10)])

    assert list(handler.list_trace_ids(end_time=WINDOW_END_S)) == []
    assert query_scroll.call_count == 10


def test_trace_scan_caps_each_slice_at_ten_requests_and_flushes_tail(handler: TopoHandler, mocker) -> None:
    handler.TRACE_ID_SCAN_SLICES = 5
    calls: Counter[str] = Counter()

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        start = kwargs["start_time"]
        calls[start] += 1
        page = calls[start]
        assert page <= 10
        if page == 1:
            return make_scroll_response([{"trace_id": "shared"}, {"trace_id": f"first-{start}"}])
        if page == 2:
            return make_scroll_response([{"trace_id": f"pending-{start}"}])
        if page == 10:
            return make_scroll_response([{"trace_id": f"last-{start}"}])
        # 重复页和 done=False 的重试空页也消耗本片的请求次数。
        return make_scroll_response([{"trace_id": "shared"}] if page % 2 else [])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    stats = TracePageStats()

    batches = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S))

    assert list(calls.values()) == [10] * 5
    assert stats.requests == 50
    assert stats.budget_exhausted is False
    assert stats.limit_reached is False
    assert len(batches) == 15
    for index, start in enumerate(calls):
        first = [f"first-{start}"]
        assert batches[3 * index] == (["shared", *first] if index == 0 else first)
        assert batches[3 * index + 1] == [f"pending-{start}"]
        assert batches[3 * index + 2] == [f"last-{start}"]


@pytest.mark.parametrize(
    "zero_route_status",
    [
        {"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "message": "empty"},
        {"code": "SPACE_IS_NOT_EXISTS", "message": "space missing"},
        None,
    ],
)
def test_list_trace_ids_stops_zero_route_slice_immediately_and_continues_next_slice(
    handler: TopoHandler, mocker, zero_route_status: dict[str, str] | None
) -> None:
    handler.TRACE_ID_SCAN_SLICES = 2
    query_scroll = mocker.patch(
        QUERY_RAW_SCROLL_TARGET,
        side_effect=[
            make_scroll_response([], done=False, result_table_id=[], status=zero_route_status),
            make_scroll_response([], done=False, result_table_id=[EXCLUSIVE_TABLE]),
            make_scroll_response([{"trace_id": "trace-next-slice"}], done=False),
            make_scroll_response([], done=True),
        ],
    )
    stats = TracePageStats()

    batches: list[list[str]] = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S))

    assert batches == [["trace-next-slice"]]
    assert query_scroll.call_count == 4
    assert query_scroll.call_args_list[0].kwargs["clear_cache"] is True
    assert query_scroll.call_args_list[1].kwargs["clear_cache"] is True
    assert "clear_cache" not in query_scroll.call_args_list[2].kwargs
    assert "clear_cache" not in query_scroll.call_args_list[3].kwargs
    assert stats.requests == 4
    assert stats.scanned_hits == 1
    assert stats.budget_exhausted is False


@pytest.mark.parametrize(
    "limit,expected,expected_requests",
    [
        (3, [["A"], ["B"], ["C"]], 3),
        (10, [["A"], ["B"], ["C", "D"]], 4),
    ],
)
def test_list_trace_ids_per_page_and_cross_page_dedup_before_limit(
    handler: TopoHandler, mocker, limit: int, expected: list[list[str]], expected_requests: int
) -> None:
    handler.TRACE_ID_MAX_SIZE = limit
    query_scroll = mocker.patch(
        QUERY_RAW_SCROLL_TARGET,
        side_effect=[
            make_scroll_response([{"trace_id": "A"}, {"trace_id": "A"}, {"trace_id": ""}, {}], done=False),
            make_scroll_response([{"trace_id": "A"}, {"trace_id": "B"}], done=False),
            make_scroll_response([{"trace_id": "B"}, {"trace_id": "C"}, {"trace_id": "D"}], done=False),
            make_scroll_response([], done=True),
        ],
    )
    stats = TracePageStats()

    assert list(handler.list_trace_ids(stats, end_time=WINDOW_END_S)) == expected
    assert query_scroll.call_count == expected_requests
    assert stats.limit_reached is (limit == 3)
    assert stats.scanned_hits == 9


def test_list_trace_ids_dedups_scroll_page_in_order_and_supports_closing(handler: TopoHandler, mocker) -> None:
    assert TopoHandler.TRACE_ID_SCAN_SLICES == 5
    assert TopoHandler.TRACE_ID_SCAN_PAGE_SIZE == 1000
    assert TopoHandler.PER_ROUND_TRACE_ID_MAX_SIZE == 100
    assert TopoHandler.TRACE_ID_MAX_SIZE == 50000

    rows: list[dict[str, Any]] = [
        *([{"trace_id": f"trace-{idx:04d}"} for idx in range(250)]),
        {"trace_id": "trace-0001"},
        {"trace_id": ""},
        {},
    ]
    query_scroll = mocker.patch(QUERY_RAW_SCROLL_TARGET, return_value=make_scroll_response(rows, done=True))
    stats = TracePageStats()

    batches = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S))

    query_scroll.assert_called_once()
    assert query_scroll.call_args.kwargs["limit"] == 1000
    assert batches == [[f"trace-{idx:04d}" for idx in range(250)]]
    assert stats.requests == 1
    assert stats.scanned_hits == len(rows)
    assert stats.limit_reached is False

    # 下游提前 close 生成器时不再发起后续续页请求。
    full_page: list[dict[str, Any]] = [{"trace_id": f"full-{idx:04d}"} for idx in range(1000)]
    query_scroll.reset_mock()
    query_scroll.return_value = make_scroll_response(full_page, done=False)
    with closing(handler.list_trace_ids(TracePageStats(), end_time=WINDOW_END_S)) as pages:
        first_batch = next(pages)
    assert len(first_batch) == 1000
    query_scroll.assert_called_once()


@pytest.mark.parametrize("end_s,first", [(3_000, 0), (3_120, 1), (3_600, 1)])
def test_busy_slice_cannot_consume_other_slices_quota_and_limit_reached_returns_true(
    handler: TopoHandler,
    discover_env: SimpleNamespace,
    mocker,
    caplog: pytest.LogCaptureFixture,
    end_s: int,
    first: int,
) -> None:
    discover_env_clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    discover_env_clock.now.return_value = real_datetime.fromtimestamp(end_s)
    handler.TRACE_ID_SCAN_SLICES = 5
    handler.TRACE_ID_MAX_SIZE = 10
    window_start = end_s - handler.TRACE_ID_LOOKBACK_SECONDS
    visited: list[int] = []

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["clear_cache"] is True
        start_s = int(kwargs["start_time"])
        end_bound_s = int(kwargs["end_time"])
        slice_index, remainder = divmod(start_s - window_start, 120)
        assert remainder == 0 and end_bound_s == start_s + 120
        visited.append(slice_index)
        # b{first} 在首片因配额截断未被采纳，不应被提前记入 seen；若各片唯一 ID 独立，每片仅贡献 2 个新 ID。
        return make_scroll_response(
            [{"trace_id": trace} for trace in ("shared", f"a{slice_index}", f"b{slice_index}", f"c{slice_index}")],
            done=False,
        )

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        return make_raw_response([make_flat_span(tid, f"{tid}-s1") for tid in trace_ids])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    stats = TracePageStats()
    batches = list(handler.list_trace_ids(stats, end_time=end_s))

    expected_order = [(first + step) % 5 for step in range(5)]
    assert visited == expected_order
    assert batches == [["shared", f"a{first}"], *([f"a{idx}", f"b{idx}"] for idx in expected_order[1:])]
    assert sum(len(batch) for batch in batches) == 10
    assert stats.limit_reached is True
    assert stats.budget_exhausted is False
    assert stats.scanned_hits == 20

    visited.clear()
    with caplog.at_level(logging.INFO, logger="apm"):
        # limit_reached=True 属于正常流量保护上限，整轮不应判为部分失败。
        assert handler.discover() is True
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "trace_count=10" in summary
    assert "trace_scan_hits=20 trace_id_limit_reached=True" in summary
    assert "budget_exhausted=False" in summary


def test_list_trace_ids_black_biz_es_fallback_marks_done_and_exits_each_slice(
    handler: TopoHandler, mocker, settings
) -> None:
    settings.APM_UNIFY_QUERY_BLACK_BIZ_LIST = [handler.bk_biz_id]
    handler.TRACE_ID_SCAN_SLICES = 2
    es_query = mocker.patch(
        "bkmonitor.data_source.data_source.BkApmTraceDataSource.query_log",
        side_effect=[
            ([{"trace_id": "es-a"}], 1),
            ([{"trace_id": "es-a"}, {"trace_id": "es-b"}], 2),
        ],
    )
    query_scroll = mocker.patch(QUERY_RAW_SCROLL_TARGET)
    stats = TracePageStats()

    batches = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S))

    assert batches == [["es-a"], ["es-b"]]
    query_scroll.assert_not_called()
    assert es_query.call_count == 2
    assert stats.requests == 2
    assert stats.budget_exhausted is False


@pytest.mark.parametrize(
    "timeout_exc",
    [
        requests.Timeout("read timed out"),
        BKAPIError(system_name="unify-query", url="/query/ts/raw_with_scroll", result="context deadline exceeded"),
    ],
)
def test_slow_slice_timeout_isolates_slice_and_continues_later_slices(
    handler: TopoHandler,
    discover_env: SimpleNamespace,
    mocker,
    caplog: pytest.LogCaptureFixture,
    timeout_exc: Exception,
) -> None:
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed
    handler.TRACE_ID_SCAN_SLICES = 5
    handler.ROUND_BUDGET_SECONDS = 40

    slice_calls: Counter[str] = Counter()

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        start_key = kwargs["start_time"]
        slice_calls[start_key] += 1
        if len(slice_calls) == 1:
            if slice_calls[start_key] == 1:
                assert kwargs["clear_cache"] is True
                return make_scroll_response([{"trace_id": "busy"}] * 5, done=False)
            assert "clear_cache" not in kwargs
            elapsed += 8.0
            raise timeout_exc
        if len(slice_calls) == 2 and slice_calls[start_key] == 1:
            return make_scroll_response([{"trace_id": "shared-tail"}, {"trace_id": "later"}], done=True)
        return make_scroll_response([], done=True)

    queried_trace_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        queried_trace_batches.append(list(trace_ids))
        return make_raw_response([make_flat_span(tid, f"{tid}-s1") for tid in trace_ids])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    assert len(slice_calls) == 5
    assert queried_trace_batches == [["busy"], ["shared-tail", "later"]]
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "trace_count=3 span_count=3" in summary
    assert "budget_exhausted=True" in summary


@pytest.mark.parametrize(
    "exc,advance_s",
    [
        (requests.Timeout("early socket timeout"), 2.0),
        (BKAPIError(system_name="unify-query", url="/query/ts/raw_with_scroll", result="bad query syntax"), 10.0),
    ],
)
def test_slice_non_timeout_or_early_timeout_still_propagates(
    handler: TopoHandler, mocker, exc: Exception, advance_s: float
) -> None:
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed
    handler.TRACE_ID_SCAN_SLICES = 5
    handler.ROUND_BUDGET_SECONDS = 40

    def query_scroll(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += advance_s
        raise exc

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    with pytest.raises(type(exc)):
        list(handler.list_trace_ids(end_time=WINDOW_END_S))


def test_get_span_keep_columns_matches_projection_contract(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(
        ApmTopoDiscoverRule,
        "get_application_rule",
        return_value=[
            make_rule(
                predicate_key="attributes.db.system",
                instance_key="attributes.db.system,attributes.net.peer.name,attributes.custom.cluster",
                endpoint_key="span_name",
            ),
            make_rule(
                predicate_key="resource.k8s.bcs.cluster.id,resource.k8s.pod.name",
                instance_key="resource.service.name,status.code",
                endpoint_key="attributes.http.route",
            ),
        ],
    )

    regular_fields = handler.get_span_keep_columns()
    for removed_field in (
        "resource",
        "attributes",
        "events",
        "links",
        "status",
        "trace_state",
        "bk_biz_id",
        "app_name",
        "end_time",
    ):
        assert removed_field not in regular_fields
    for base_field in (
        "trace_id",
        "span_id",
        "parent_span_id",
        "span_name",
        "kind",
        "start_time",
        "elapsed_time",
        "resource.service.name",
        "resource.bk.instance.id",
        "resource.net.host.ip",
        "resource.telemetry.sdk.name",
        "resource.telemetry.sdk.version",
        "resource.telemetry.sdk.language",
    ):
        assert base_field in regular_fields
    assert "attributes.http.method" in regular_fields
    assert "attributes.peer.service" in regular_fields
    assert "attributes.trpc.namespace" not in regular_fields
    assert "attributes.gen_ai.operation.name" in regular_fields
    assert "attributes.gen_ai.span.kind" in regular_fields
    assert "attributes.langfuse.observation.type" in regular_fields
    assert "attributes.custom.cluster" in regular_fields
    assert "attributes.http.route" in regular_fields
    assert "resource.k8s.bcs.cluster.id" in regular_fields
    assert "resource.k8s.pod.name" in regular_fields
    assert "resource.k8s.namespace.name" not in regular_fields
    assert "status.code" in regular_fields
    assert "attributes.chain.type" not in regular_fields
    assert len(regular_fields) == len(set(regular_fields))

    handler.app_name = "bkapp_ai0us0_agent"
    aidev_fields = handler.get_span_keep_columns()
    for aidev_key in (
        "attributes.chain.type",
        "attributes.agent.info.code",
        "attributes.agent.info.id",
        "attributes.agent.info.name",
        "attributes.traceloop.span.kind",
        "attributes.llm.request.type",
    ):
        assert aidev_key in aidev_fields


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize(
    "retention,now_offset_s,max_lookback_days,expected_days,expected_end_s",
    [
        (365, 45, 1, 1, WINDOW_END_S + 45 + 300),
        (1, -10, 3, 1, WINDOW_END_S + 300),
        (None, 0, 1, 1, WINDOW_END_S + 300),
    ],
)
def test_iter_span_batches_fetches_single_batch_with_bounded_window_and_restores_empty_attributes(
    handler: TopoHandler,
    mocker,
    shared: bool,
    retention: Any,
    now_offset_s: int,
    max_lookback_days: int,
    expected_days: int,
    expected_end_s: int,
) -> None:
    assert TopoHandler.SPAN_FETCH_MAX_LOOKBACK_DAYS == 1
    assert TopoHandler.SPAN_FETCH_END_BUFFER_SECONDS == 300
    table_id = SHARED_TABLE if shared else EXCLUSIVE_TABLE
    handler.datasource = SimpleNamespace(result_table_id=table_id, retention=retention)
    mocker.patch.object(handler, "SPAN_FETCH_MAX_LOOKBACK_DAYS", max_lookback_days)
    clock = mocker.patch("apm.core.discover.base.time")
    clock.time.return_value = WINDOW_END_S + now_offset_s
    rows = [
        make_flat_span("trace-a", "span-1", service_name="collector"),
        make_flat_span(
            "trace-a",
            "span-2",
            service_name="query",
            extra={"attributes.http.method": "GET", "attributes.db.system": "mysql"},
        ),
        make_flat_span("trace-b", "span-3", service_name="collector", extra={"attributes.rpc.system": "grpc"}),
    ]
    query_raw = mocker.patch(QUERY_RAW_TARGET, return_value=make_raw_response(rows))

    fetch_stats = SpanFetchStats()
    batch_iter = handler.iter_span_batches(
        ["trace-a", "trace-b", "trace-a", ""],
        stats=fetch_stats,
        end_time=WINDOW_END_S,
    )
    # 生成器在迭代取批时才发起请求。
    query_raw.assert_not_called()
    (spans,) = list(batch_iter)

    assert len(spans) == 3
    assert [span["span_id"] for span in spans] == ["span-1", "span-2", "span-3"]
    # 无命中 attributes 子键的 Span 补空字典，未投影的 status 不再额外补空字典。
    assert spans[0]["attributes"] == {}
    assert spans[0]["resource"] == {"service.name": "collector"}
    assert "status" not in spans[0]
    assert "__index" not in spans[0]
    assert "_meta" not in spans[0]
    assert spans[1]["attributes"] == {"http.method": "GET", "db.system": "mysql"}
    assert fetch_stats == SpanFetchStats(requests=1)

    query_raw.assert_called_once()
    kwargs = query_raw.call_args.kwargs
    assert kwargs["start_time"] == str(WINDOW_END_S - expected_days * 86_400)
    assert kwargs["end_time"] == str(expected_end_s)
    assert kwargs["limit"] == apm_constants.DISCOVER_BATCH_SIZE
    assert kwargs["_from"] == 0
    assert kwargs["order_by"] == ["trace_id", "start_time", "-elapsed_time", "span_id"]
    assert "scroll" not in kwargs
    assert "result_table_options" not in kwargs
    query_item = kwargs["query_list"][0]
    assert query_item["table_id"] == table_id
    field_list = query_item["conditions"]["field_list"]
    assert {"field_name": "trace_id", "value": ["trace-a", "trace-b"], "op": "eq"} in field_list
    if shared:
        assert {"field_name": "bk_biz_id", "value": ["2"], "op": "eq"} in field_list
        assert {"field_name": "app_name", "value": ["demo"], "op": "eq"} in field_list


def test_discover_recovers_cross_window_parent_root_span_without_shifting_checkpoint(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker
) -> None:
    handler.datasource = SimpleNamespace(result_table_id=EXCLUSIVE_TABLE, retention=365)
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = 40.0
    clock.time.return_value = 10_040

    created_roots: list[Any] = []
    mocker.patch.object(
        ApmTopoDiscoverRule,
        "get_application_rule",
        return_value=[
            SimpleNamespace(
                topo_kind="service",
                category_id=ApmTopoDiscoverRule.APM_TOPO_CATEGORY_OTHER,
                endpoint_key="span_name",
                instance_key="",
                predicate_key="",
                type="category",
                sort=0,
            )
        ],
    )
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[RootEndpointDiscover])
    mocker.patch.object(RootEndpointDiscover, "get_remain_data", return_value={})
    mocker.patch.object(RootEndpointDiscover, "handle_cache_refresh_after_create")
    mocker.patch.object(RootEndpointDiscover, "clear_if_overflow")
    mocker.patch.object(RootEndpointDiscover, "clear_expired")
    mocker.patch.object(
        RootEndpoint.objects,
        "bulk_create",
        side_effect=lambda objs: created_roots.extend(objs),
    )

    # 子 Span 在轮次起点 t0=10000 前结束被 Stage 1 枚举；父/Root SERVER Span 在 t0 后 (10025s) 结束。
    all_trace_rows: list[dict[str, Any]] = [
        make_flat_span(
            "trace-cross",
            "span-root",
            service_name="collector",
            kind=2,
            extra={
                "parent_span_id": "",
                "span_name": "GET /entry",
                "start_time": 9_995_000_000,
                "end_time": 10_025_000_000,
                "elapsed_time": 30_000_000,
            },
        ),
        make_flat_span(
            "trace-cross",
            "span-child",
            service_name="query",
            kind=2,
            extra={
                "parent_span_id": "span-root",
                "span_name": "GET /internal",
                "start_time": 9_996_000_000,
                "end_time": 9_999_000_000,
                "elapsed_time": 3_000_000,
            },
        ),
    ]

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["start_time"] == "9400"
        assert kwargs["end_time"] == "10000"
        return make_scroll_response([{"trace_id": "trace-cross"}], done=True)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        # 365d 保留期被封顶为 1d（10000 - 86400 -> 夹紧为 1），右边界推进至 10040 + 300 = 10340。
        assert kwargs["start_time"] == "1"
        assert kwargs["end_time"] == "10340"
        start_us = int(kwargs["start_time"]) * 1_000_000
        end_us = int(kwargs["end_time"]) * 1_000_000
        matched = [row for row in all_trace_rows if start_us <= row["end_time"] <= end_us]
        return make_raw_response(matched)

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    cache = ApmCacheHandler()
    check_key = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, handler.bk_biz_id, handler.app_name)

    assert handler.discover() is True
    assert [(obj.service_name, obj.endpoint_name) for obj in created_roots] == [("collector", "GET /entry")]
    assert discover_env.redis_client.get(check_key) == "10000"


def test_iter_span_batches_empty_input_skips_query(handler: TopoHandler, mocker) -> None:
    query_raw = mocker.patch(QUERY_RAW_TARGET)

    assert list(handler.iter_span_batches([], end_time=WINDOW_END_S)) == []
    assert list(handler.iter_span_batches([""], end_time=WINDOW_END_S)) == []
    query_raw.assert_not_called()


@pytest.mark.parametrize(
    "side_effect,expected_batches,expected_requests",
    [
        ([RuntimeError("primary query failed")], [], 1),
        (
            [
                # 首次返回非 trace_id 全局有序的满页，触发安全二分拆批，左子批失败隔离不影响右子批。
                make_raw_response([make_flat_span("trace-b", "span-2"), make_flat_span("trace-a", "span-1")]),
                RuntimeError("split query failed"),
                make_raw_response([make_flat_span("trace-b", "span-2")]),
            ],
            [["span-2"]],
            3,
        ),
        (
            [
                make_raw_response([make_flat_span("trace-a", "span-1"), make_flat_span("trace-a", "span-2")]),
                RuntimeError("remaining ids query failed"),
            ],
            [["span-1", "span-2"]],
            2,
        ),
    ],
)
def test_iter_span_batches_marks_failed_batch_on_query_error_and_isolates_sub_batches(
    handler: TopoHandler,
    mocker,
    side_effect: list[Any],
    expected_batches: list[list[str]],
    expected_requests: int,
) -> None:
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 2)
    mocker.patch(QUERY_RAW_TARGET, side_effect=side_effect)

    fetch_stats = SpanFetchStats()
    batches = list(handler.iter_span_batches(["trace-a", "trace-b"], stats=fetch_stats, end_time=WINDOW_END_S))

    assert [[span["span_id"] for span in batch] for batch in batches] == expected_batches
    assert fetch_stats == SpanFetchStats(
        requests=expected_requests,
        failed_batches=1,
    )


def test_iter_span_batches_retries_large_batch_failure_in_100_id_groups(handler: TopoHandler, mocker) -> None:
    """大于 100 个 ID 的整页回查失败时按 100 个 ID 一组重试，小批重试失败才单独计入 failed_batches。"""
    mocker.patch.object(handler, "PER_ROUND_TRACE_ID_MAX_SIZE", 2)
    queried_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        ids = list(extract_trace_ids(kwargs))
        queried_batches.append(ids)
        if len(ids) > 2:
            raise RuntimeError("large batch payload timeout")
        if ids == ["t3", "t4"]:
            raise RuntimeError("small batch failure")
        return make_raw_response([make_flat_span(tid, f"{tid}-s1") for tid in sorted(ids)])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    fetch_stats = SpanFetchStats()
    batches = list(handler.iter_span_batches(["t1", "t2", "t3", "t4", "t5"], stats=fetch_stats, end_time=WINDOW_END_S))

    assert queried_batches == [["t1", "t2", "t3", "t4", "t5"], ["t1", "t2"], ["t3", "t4"], ["t5"]]
    assert [[span["span_id"] for span in batch] for batch in batches] == [["t1-s1", "t2-s1"], ["t5-s1"]]
    assert fetch_stats == SpanFetchStats(requests=4, failed_batches=1)

    # 大批请求失败时若恰好耗尽整轮预算，停止拆批重试且不计入小批 failed_batches。
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed
    clock.time.return_value = WINDOW_END_S

    def query_raw_overtime(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed = 605.0
        raise RuntimeError("large batch timed out across deadline")

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw_overtime)
    overtime_stats = SpanFetchStats()
    assert (
        list(
            handler.iter_span_batches(
                ["t1", "t2", "t3"], stats=overtime_stats, end_time=WINDOW_END_S, round_deadline=600.0
            )
        )
        == []
    )
    assert overtime_stats == SpanFetchStats(requests=1, failed_batches=0, budget_exhausted=True)


def test_iter_span_batches_ordered_prefix_streaming_and_unsorted_fallback(handler: TopoHandler, mocker) -> None:
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 3)
    requested_batches: list[list[str]] = []
    spans_by_trace: dict[str, list[dict[str, Any]]] = {
        "trace-heavy-1": [
            make_flat_span("trace-heavy-1", f"h1-{idx}", extra={"start_time": 1_000 + idx * 10}) for idx in range(5)
        ],
        "trace-heavy-2": [
            make_flat_span("trace-heavy-2", f"h2-{idx}", extra={"start_time": 1_005 + idx * 10}) for idx in range(5)
        ],
        "s1": [make_flat_span("s1", "s1-1", extra={"start_time": 5_000})],
        "s2": [make_flat_span("s2", "s2-1", extra={"start_time": 6_000})],
        **{
            tid: [
                make_flat_span(tid, f"{tid}-1", extra={"start_time": 2_000 + ord(tid) * 10}),
                make_flat_span(tid, f"{tid}-2", extra={"start_time": 2_005 + ord(tid) * 10}),
            ]
            for tid in "abcd"
        },
    }

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["_from"] == 0
        assert kwargs["limit"] == 3
        assert kwargs["order_by"] == ["trace_id", "start_time", "-elapsed_time", "span_id"]
        trace_ids = extract_trace_ids(kwargs)
        requested_batches.append(list(trace_ids))
        matched = sorted(
            (row for tid in trace_ids for row in spans_by_trace[tid]),
            key=lambda row: (row["trace_id"], row["start_time"], -row["elapsed_time"], row["span_id"]),
        )
        return make_raw_response(matched[: kwargs["limit"]])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    # 1. 均匀混合满页：按 trace_id 连续返回，截除末尾可能被截断的 Trace 并立即消费已完成前缀（4 次请求替代原 7 次二分）。
    uniform_stats = SpanFetchStats()
    uniform_batches = list(handler.iter_span_batches(list("abcd"), stats=uniform_stats, end_time=WINDOW_END_S))
    assert requested_batches == [list("abcd"), ["b", "c", "d"], ["c", "d"], ["d"]]
    assert [[span["span_id"] for span in batch] for batch in uniform_batches] == [
        ["a-1", "a-2"],
        ["b-1", "b-2"],
        ["c-1", "c-2"],
        ["d-1", "d-2"],
    ]
    assert uniform_stats == SpanFetchStats(requests=4)

    # 2. 单条重 Trace 独占满页：直接交付上限内前缀，仅对剩余 ID 续查。
    requested_batches.clear()
    single_heavy_stats = SpanFetchStats()
    single_heavy_batches = list(
        handler.iter_span_batches(["s1", "s2", "trace-heavy-1"], stats=single_heavy_stats, end_time=WINDOW_END_S)
    )
    assert requested_batches == [["s1", "s2", "trace-heavy-1"], ["trace-heavy-1"]]
    assert [[span["span_id"] for span in batch] for batch in single_heavy_batches] == [
        ["s1-1", "s2-1"],
        ["h1-0", "h1-1", "h1-2"],
    ]
    assert single_heavy_stats == SpanFetchStats(requests=2)

    # 3. 多条重 Trace 混合普通 Trace：按全局字典序依次消费完整普通 Trace 与每条重 Trace 的上限前缀（3 次请求替代原 4 次）。
    requested_batches.clear()
    interleaved_stats = SpanFetchStats()
    interleaved_batches = list(
        handler.iter_span_batches(
            ["trace-heavy-1", "trace-heavy-2", "s1"], stats=interleaved_stats, end_time=WINDOW_END_S
        )
    )
    assert requested_batches == [
        ["trace-heavy-1", "trace-heavy-2", "s1"],
        ["trace-heavy-1", "trace-heavy-2"],
        ["trace-heavy-2"],
    ]
    assert [[span["span_id"] for span in batch] for batch in interleaved_batches] == [
        ["s1-1"],
        ["h1-0", "h1-1", "h1-2"],
        ["h2-0", "h2-1", "h2-2"],
    ]
    assert interleaved_stats == SpanFetchStats(requests=3)


def test_discover_streams_completed_prefix_and_unsorted_fallback_left_before_right(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 2)
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    mocker.patch.object(handler, "list_trace_ids", return_value=(page for page in (["trace-a", "trace-b"],)))
    events: list[tuple[str, list[str]]] = []
    spans_by_trace = {
        "trace-a": [
            make_flat_span("trace-a", "a-1", extra={"start_time": 110}),
            make_flat_span("trace-a", "a-2", extra={"start_time": 115}),
        ],
        "trace-b": [
            make_flat_span("trace-b", "b-1", extra={"start_time": 100}),
            make_flat_span("trace-b", "b-2", extra={"start_time": 120}),
        ],
    }

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += 3.0
        trace_ids = list(extract_trace_ids(kwargs))
        events.append(("query", trace_ids))
        # 模拟未按 trace_id 排序的异常后端返回 ["trace-b", "trace-a"]，验证触发安全二分拆批且左半先消费后查右半。
        matched = sorted((row for tid in trace_ids for row in spans_by_trace[tid]), key=lambda row: row["start_time"])
        return make_raw_response(matched[: kwargs["limit"]])

    def fake_discover_spans(spans: list[dict[str, Any]], template: Any, is_fallback: bool = False) -> bool:
        nonlocal elapsed
        elapsed += 5.0 if is_fallback else 2.0
        if not is_fallback:
            events.append(("discover", [span["span_id"] for span in spans]))
        return True

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    mocker.patch.object(handler, "_discover_spans", side_effect=fake_discover_spans)

    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is True

    # 未按 trace_id 排序时安全回退二分：左半子批查完后立即交付发现器消费，随后才发起右半子批查询。
    assert events == [
        ("query", ["trace-a", "trace-b"]),
        ("query", ["trace-a"]),
        ("discover", ["a-1", "a-2"]),
        ("query", ["trace-b"]),
        ("discover", ["b-1", "b-2"]),
    ]
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "span_count=4" in summary
    assert "span_fetch_requests=3 span_fetch_duration_s=9.000 regular_discovery_duration_s=4.000" in summary
    assert "fallback_duration_s=5.000" in summary


def test_discover_stops_on_span_fetch_round_deadline_and_enters_fallback(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 2)
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    mocker.patch.object(
        handler,
        "list_trace_ids",
        return_value=(page for page in (["trace-heavy", "trace-missed"], ["trace-next-batch"])),
    )
    queried_batches: list[list[str]] = []
    dispatched_batches: list[list[dict[str, Any]]] = []

    def fake_discover_spans(spans: list[dict[str, Any]], template: Any, is_fallback: bool = False) -> bool:
        if not is_fallback:
            dispatched_batches.append(spans)
        return True

    mocker.patch.object(handler, "_discover_spans", side_effect=fake_discover_spans)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        queried_batches.append(list(extract_trace_ids(kwargs)))
        elapsed = 605.0
        return make_raw_response([make_flat_span("trace-heavy", "h-1"), make_flat_span("trace-heavy", "h-2")])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    # 首批满上限后跨过整轮 600 s 截止线：保留并消费已拉回的 2 条 Span，跳过拆批与下一批并进入兜底发现。
    assert queried_batches == [["trace-heavy", "trace-missed"]]
    assert len(dispatched_batches) == 1
    assert [span["span_id"] for span in dispatched_batches[0]] == ["h-1", "h-2"]
    discover_env.span_query_cls.return_value.query_group_list.assert_called_once()
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "span_count=2" in summary
    assert "failed_batches=0 budget_exhausted=True" in summary


def test_discover_enumeration_error_propagates_without_fallback_or_heartbeat(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker
) -> None:
    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=RuntimeError("uq 502 on enum"))

    with pytest.raises(RuntimeError, match="uq 502 on enum"):
        handler.discover()

    discover_env.span_query_cls.return_value.query_group_list.assert_not_called()
    discover_env.heartbeat.assert_not_called()


def test_discover_continues_next_page_after_partial_batch_failure(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker
) -> None:
    mocker.patch.object(handler, "list_trace_ids", return_value=(page for page in (["trace-bad"], ["trace-ok"])))
    dispatched_batches: list[list[dict[str, Any]]] = []

    def fake_discover_spans(spans: list[dict[str, Any]], template: Any, is_fallback: bool = False) -> bool:
        if not is_fallback and spans:
            dispatched_batches.append(spans)
        return True

    mocker.patch.object(handler, "_discover_spans", side_effect=fake_discover_spans)
    mocker.patch(
        QUERY_RAW_TARGET,
        side_effect=[
            RuntimeError("uq timeout on page 1"),
            make_raw_response([make_flat_span("trace-ok", "span-ok")]),
        ],
    )

    assert handler.discover() is False
    assert len(dispatched_batches) == 1
    assert [span["span_id"] for span in dispatched_batches[0]] == ["span-ok"]
    discover_env.span_query_cls.return_value.query_group_list.assert_called_once()


def test_discover_returns_false_when_enumeration_budget_exhausted_and_keeps_fallback_checkpoint(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch.object(handler, "TRACE_ID_SCAN_PAGE_SIZE", 1)
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    enum_call = 0

    def query_scroll(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, enum_call
        enum_call += 1
        if enum_call == 1:
            return make_scroll_response([{"trace_id": "trace-a"}], done=False)
        # 第 2 页枚举耗时 20 s 后跨过 600 s 截止线，返回含 trace-b 的非空页被丢弃。
        elapsed += 20.0
        return make_scroll_response([{"trace_id": "trace-b"}], done=False)

    def query_raw(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed = 590.0
        return make_raw_response([make_flat_span("trace-a", "span-a")])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    cache = ApmCacheHandler()
    check_key = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, handler.bk_biz_id, handler.app_name)

    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    # 兜底检查点仍按原契约推进，任务返回 False（status=partial）且日志标记 budget_exhausted=True。
    assert discover_env.redis_client.get(check_key) == "10000"
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "budget_exhausted=True" in summary


def test_last_slice_overtime_page_at_round_deadline_marks_budget_exhausted_without_polluting_seen(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    handler.TRACE_ID_SCAN_SLICES = 5
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    first_page_ids = [f"last-{i:03d}" for i in range(100)]
    scroll_calls = 0

    def query_scroll(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, scroll_calls
        scroll_calls += 1
        # 前 4 个切片均为空页立即结束。
        if scroll_calls <= 4:
            return make_scroll_response([], done=True)
        # 末片第 1 页下发 100 个 ID。
        if scroll_calls == 5:
            return make_scroll_response([{"trace_id": tid} for tid in first_page_ids], done=False)
        # 末片第 2 页返回新 ID 时耗时恰好抵达整轮 round_deadline，不下发且必须标记 budget_exhausted。
        elapsed = float(handler.ROUND_BUDGET_SECONDS)
        return make_scroll_response([{"trace_id": "last-tail"}], done=True)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        return make_raw_response([make_flat_span(tid, f"{tid}-s1") for tid in trace_ids])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocked_raw = mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    mocked_raw.assert_called_once()
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "trace_count=100" in summary
    assert "trace_scan_hits=101" in summary
    assert "budget_exhausted=True" in summary


def test_list_trace_ids_checks_round_deadline_before_first_request(handler: TopoHandler, mocker) -> None:
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = 601.0
    query_scroll = mocker.patch(QUERY_RAW_SCROLL_TARGET)
    stats = TracePageStats()

    pages = list(handler.list_trace_ids(stats, end_time=WINDOW_END_S, round_deadline=600.0))

    assert pages == []
    query_scroll.assert_not_called()
    assert stats == TracePageStats(budget_exhausted=True)


def test_iter_span_batches_completed_batch_at_round_deadline_does_not_mark_budget_exhausted(
    handler: TopoHandler, mocker
) -> None:
    elapsed = 596.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed

    def query_raw(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed = 601.0
        return make_raw_response([make_flat_span("trace-only", "s-1")])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    fetch_stats = SpanFetchStats()
    (recovered,) = list(
        handler.iter_span_batches(["trace-only"], stats=fetch_stats, end_time=WINDOW_END_S, round_deadline=600.0)
    )
    assert [span["span_id"] for span in recovered] == ["s-1"]
    assert fetch_stats == SpanFetchStats(requests=1, budget_exhausted=False)


@pytest.mark.parametrize("current_time", [600.0, 601.0])
def test_iter_span_batches_checks_round_deadline_before_first_request(
    handler: TopoHandler,
    mocker,
    current_time: float,
) -> None:
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = current_time
    query_raw = mocker.patch(QUERY_RAW_TARGET)

    fetch_stats = SpanFetchStats()
    batches = list(
        handler.iter_span_batches(["trace-a"], stats=fetch_stats, end_time=WINDOW_END_S, round_deadline=600.0)
    )

    query_raw.assert_not_called()
    assert batches == []
    assert fetch_stats == SpanFetchStats(requests=0, budget_exhausted=True)


@pytest.mark.parametrize(
    "datasource,expected",
    [
        (None, False),
        (SimpleNamespace(result_table_id=""), False),
        (SimpleNamespace(result_table_id=EXCLUSIVE_TABLE), True),
        (SimpleNamespace(result_table_id=SHARED_TABLE), True),
    ],
)
def test_is_valid_requires_initialized_result_table_id(handler: TopoHandler, datasource: Any, expected: bool) -> None:
    handler.datasource = datasource
    assert handler.is_valid() is expected

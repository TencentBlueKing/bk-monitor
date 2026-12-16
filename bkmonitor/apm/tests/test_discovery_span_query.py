import logging
from collections import Counter
from contextlib import closing
from datetime import datetime as real_datetime
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest
import requests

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
    mocker.patch("apm.core.discover.base.ThreadPool").return_value.map_ignore_exception.side_effect = lambda fn, args: [
        fn(*item) for item in args
    ]
    return SimpleNamespace(redis_client=redis_client, span_query_cls=span_query_cls, heartbeat=heartbeat)


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("processing_s,budget_exhausted", [(60, False), (598, True)])
def test_list_trace_ids_uses_query_builder_is_scroll_doc_order_and_done_contract(
    handler: TopoHandler, mocker, shared: bool, processing_s: int, budget_exhausted: bool
) -> None:
    table_id = SHARED_TABLE if shared else EXCLUSIVE_TABLE
    handler.datasource.result_table_id = table_id
    mocker.patch.object(handler, "TRACE_ID_SCAN_PAGE_SIZE", 2)
    mocker.patch.object(handler, "PER_ROUND_TRACE_ID_MAX_SIZE", 2)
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
    assert len(batches) == 10
    for index, start in enumerate(calls):
        first = [f"first-{start}"]
        assert batches[2 * index] == (["shared", *first] if index == 0 else first)
        assert batches[2 * index + 1] == [f"pending-{start}", f"last-{start}"]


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
        (3, [["A"], ["B", "C"]], 3),
        (10, [["A"], ["B", "C"], ["D"]], 4),
    ],
)
def test_list_trace_ids_sample_sent_early_flush_and_cross_page_dedup_before_limit(
    handler: TopoHandler, mocker, limit: int, expected: list[list[str]], expected_requests: int
) -> None:
    handler.PER_ROUND_TRACE_ID_MAX_SIZE = 2
    handler.TRACE_ID_MAX_SIZE = limit
    query_scroll = mocker.patch(
        QUERY_RAW_SCROLL_TARGET,
        side_effect=[
            make_scroll_response([{"trace_id": "A"}, {"trace_id": ""}, {}], done=False),
            make_scroll_response([{"trace_id": "A"}, {"trace_id": "B"}], done=False),
            make_scroll_response([{"trace_id": "B"}, {"trace_id": "C"}, {"trace_id": "D"}], done=False),
            make_scroll_response([], done=True),
        ],
    )
    stats = TracePageStats()

    assert list(handler.list_trace_ids(stats, end_time=WINDOW_END_S)) == expected
    assert query_scroll.call_count == expected_requests
    assert stats.limit_reached is (limit == 3)
    assert stats.scanned_hits == 8


def test_list_trace_ids_fetches_1000_page_yields_100_batches_and_supports_closing(handler: TopoHandler, mocker) -> None:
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
    assert [len(batch) for batch in batches] == [100, 100, 50]
    assert [tid for batch in batches for tid in batch] == [f"trace-{idx:04d}" for idx in range(250)]
    assert stats.requests == 1
    assert stats.scanned_hits == len(rows)
    assert stats.limit_reached is False

    # 下游提前 close 生成器时不再发起后续续页请求。
    full_page: list[dict[str, Any]] = [{"trace_id": f"full-{idx:04d}"} for idx in range(1000)]
    query_scroll.reset_mock()
    query_scroll.return_value = make_scroll_response(full_page, done=False)
    with closing(handler.list_trace_ids(TracePageStats(), end_time=WINDOW_END_S)) as pages:
        first_batch = next(pages)
    assert len(first_batch) == 100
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
            if slice_calls[start_key] == 2:
                # 首片第 2 页不足整批被暂存到尾批；随后第 3 页在切片截止线超时时不得越预算下发，也不得提前污染跨片 seen。
                return make_scroll_response([{"trace_id": "shared-tail"}], done=False)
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
    for removed_field in ("attributes", "events", "links", "status", "trace_state", "bk_biz_id", "app_name"):
        assert removed_field not in regular_fields
    for base_field in (
        "trace_id",
        "span_id",
        "parent_span_id",
        "span_name",
        "kind",
        "start_time",
        "end_time",
        "elapsed_time",
        "resource",
    ):
        assert base_field in regular_fields
    assert "attributes.http.method" in regular_fields
    assert "attributes.trpc.namespace" in regular_fields
    assert "attributes.gen_ai.operation.name" in regular_fields
    assert "attributes.gen_ai.span.kind" in regular_fields
    assert "attributes.langfuse.observation.type" in regular_fields
    assert "attributes.custom.cluster" in regular_fields
    assert "attributes.http.route" in regular_fields
    assert "resource.k8s.bcs.cluster.id" not in regular_fields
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
def test_list_span_by_trace_ids_paginates_by_offset_stops_on_short_page_and_restores_empty_attributes(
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
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 2)
    clock = mocker.patch("apm.core.discover.base.time")
    clock.time.return_value = WINDOW_END_S + now_offset_s
    page1_rows = [
        make_flat_span("trace-a", "span-1", service_name="collector"),
        make_flat_span(
            "trace-a",
            "span-2",
            service_name="query",
            extra={"attributes.http.method": "GET", "attributes.db.system": "mysql"},
        ),
    ]
    # 第 2 页 1 条 < SPAN_PAGE_SIZE(2)，应提前终止，不再请求第 3 页空尾页。
    page2_rows = [
        make_flat_span("trace-b", "span-3", service_name="collector", extra={"attributes.rpc.system": "grpc"})
    ]
    query_raw = mocker.patch(
        QUERY_RAW_TARGET,
        side_effect=[
            make_raw_response(page1_rows),
            make_raw_response(page2_rows),
        ],
    )

    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(["trace-a", "trace-b"], stats=fetch_stats, end_time=WINDOW_END_S)

    assert len(spans) == 3
    assert [span["span_id"] for span in spans] == ["span-1", "span-2", "span-3"]
    # 无命中 attributes 子键的 Span 补空字典，未投影的 status 不再额外补空字典。
    assert spans[0]["attributes"] == {}
    assert spans[0]["resource"] == {"service.name": "collector"}
    assert "status" not in spans[0]
    assert "__index" not in spans[0]
    assert "_meta" not in spans[0]
    assert spans[1]["attributes"] == {"http.method": "GET", "db.system": "mysql"}
    assert fetch_stats == SpanFetchStats(requests=2)

    assert query_raw.call_count == 2
    first_kwargs = query_raw.call_args_list[0].kwargs
    assert first_kwargs["start_time"] == str(WINDOW_END_S - expected_days * 86_400)
    assert first_kwargs["end_time"] == str(expected_end_s)
    assert first_kwargs["limit"] == 2
    assert first_kwargs["_from"] == 0
    assert first_kwargs["order_by"] == ["-end_time", "span_id"]
    assert "scroll" not in first_kwargs
    assert "result_table_options" not in first_kwargs
    query_item = first_kwargs["query_list"][0]
    assert query_item["table_id"] == table_id
    field_list = query_item["conditions"]["field_list"]
    assert {"field_name": "trace_id", "value": ["trace-a", "trace-b"], "op": "eq"} in field_list
    if shared:
        assert {"field_name": "bk_biz_id", "value": ["2"], "op": "eq"} in field_list
        assert {"field_name": "app_name", "value": ["demo"], "op": "eq"} in field_list
    assert query_raw.call_args_list[1].kwargs["_from"] == 2
    assert query_raw.call_args_list[1].kwargs["limit"] == 2
    assert query_raw.call_args_list[1].kwargs["end_time"] == str(expected_end_s)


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


def test_list_span_by_trace_ids_sorts_by_end_time_desc_and_span_id_for_tie_stability(
    handler: TopoHandler, mocker
) -> None:
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 2)
    rows: list[dict[str, Any]] = [
        make_flat_span("trace-c", "0000000000000002", extra={"__doc_id": "doc-c"}),
        make_flat_span("trace-a", "0000000000000001", extra={"__doc_id": "doc-a"}),
        make_flat_span("trace-b", "0000000000000009", extra={"end_time": WINDOW_END_US, "__doc_id": "doc-b"}),
    ]

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        order_by: list[str] = kwargs["order_by"]
        ordered: list[dict[str, Any]] = sorted(
            rows,
            key=lambda item: tuple(-item[field[1:]] if field.startswith("-") else item[field] for field in order_by),
        )
        page: list[dict[str, Any]] = [
            dict(item) for item in ordered[kwargs["_from"] : kwargs["_from"] + kwargs["limit"]]
        ]
        return make_raw_response(page)

    mocked_query = mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    spans: list[dict[str, Any]] = handler.list_span_by_trace_ids(
        [row["trace_id"] for row in rows], end_time=WINDOW_END_S
    )

    assert [call.kwargs["order_by"] for call in mocked_query.call_args_list] == [
        ["-end_time", "span_id"],
        ["-end_time", "span_id"],
    ]
    assert [span["span_id"] for span in spans] == [
        "0000000000000009",
        "0000000000000001",
        "0000000000000002",
    ]


def test_list_span_by_trace_ids_empty_input_skips_query(handler: TopoHandler, mocker) -> None:
    query_raw = mocker.patch(QUERY_RAW_TARGET)

    assert handler.list_span_by_trace_ids([], end_time=WINDOW_END_S) == []
    query_raw.assert_not_called()


@pytest.mark.parametrize(
    "side_effect,expected_requests",
    [
        ([RuntimeError("first page failed")], 1),
        (
            [
                make_raw_response([make_flat_span("trace-a", "span-1"), make_flat_span("trace-a", "span-2")]),
                RuntimeError("second page failed"),
            ],
            2,
        ),
    ],
)
def test_list_span_by_trace_ids_discards_incomplete_batch_on_query_error_and_marks_partial(
    handler: TopoHandler, mocker, side_effect: list[Any], expected_requests: int
) -> None:
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 2)
    query_raw = mocker.patch(QUERY_RAW_TARGET, side_effect=side_effect)

    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(["trace-a", "trace-b"], stats=fetch_stats, end_time=WINDOW_END_S)

    assert spans == []
    assert fetch_stats == SpanFetchStats(
        requests=expected_requests,
        partial_batches=1,
        skipped_trace_ids=2,
    )

    # 同一实例再次独立调用时不应残留上次的计数状态。
    query_raw.side_effect = None
    query_raw.return_value = make_raw_response([make_flat_span("trace-c", "span-c")])
    next_stats = SpanFetchStats()
    recovered = handler.list_span_by_trace_ids(["trace-c"], stats=next_stats, end_time=WINDOW_END_S)
    assert [span["span_id"] for span in recovered] == ["span-c"]
    assert next_stats == SpanFetchStats(requests=1)


def test_circuit_breaker_default_10000_max_spans_never_requests_offset_10000(handler: TopoHandler, mocker) -> None:
    assert TopoHandler.SPAN_PAGE_SIZE == 2000
    assert TopoHandler.SPAN_BATCH_MAX_SPANS == 10000

    seen_offsets: list[int] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        offset = kwargs["_from"]
        limit = kwargs["limit"]
        assert offset + limit <= 10000
        seen_offsets.append(offset)
        trace_ids = extract_trace_ids(kwargs)
        if "trace-giant" in trace_ids:
            # 单条巨型 Trace 在前缀中已占满 10,000 条上限时直接确认跳过，无需重复单 ID 复验。
            rows = [make_flat_span("trace-giant", f"s-{offset + idx}") for idx in range(2000)]
            return make_raw_response(rows)
        return make_raw_response([make_flat_span("trace-normal", "n-1")])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(["trace-giant", "trace-normal"], stats=fetch_stats, end_time=WINDOW_END_S)

    assert [span["span_id"] for span in spans] == ["n-1"]
    assert seen_offsets == [0, 2000, 4000, 6000, 8000, 0]
    assert fetch_stats == SpanFetchStats(requests=6, partial_batches=1, skipped_trace_ids=1)


def test_circuit_breaker_max_spans_recovers_normal_first_then_verifies_and_skips_true_giant_trace(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 10)
    requested_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        if kwargs["_from"] == 0:
            requested_batches.append(list(trace_ids))
        if trace_ids == ["trace-giant"]:
            return make_raw_response([make_flat_span("trace-giant", f"g-{i}") for i in range(10)])
        if "trace-giant" in trace_ids:
            rows = [make_flat_span("trace-giant", f"g-{i}") for i in range(8)] + [
                make_flat_span("trace-a", "a-1"),
                make_flat_span("trace-b", "b-1"),
            ]
            return make_raw_response(rows)
        return make_raw_response([make_flat_span(tid, f"{tid}-1") for tid in trace_ids])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    fetch_stats = SpanFetchStats()
    with caplog.at_level(logging.WARNING, logger="apm"):
        spans = handler.list_span_by_trace_ids(
            ["trace-a", "trace-giant", "trace-b"], stats=fetch_stats, end_time=WINDOW_END_S
        )

    assert [span["trace_id"] for span in spans] == ["trace-a", "trace-b"]
    # 嫌疑重 Trace (< SPAN_BATCH_MAX_SPANS) 排在其余正常 ID 之后单独验证，单查仍超限时才确认跳过。
    assert requested_batches == [["trace-a", "trace-giant", "trace-b"], ["trace-a", "trace-b"], ["trace-giant"]]
    assert fetch_stats == SpanFetchStats(requests=3, partial_batches=1, skipped_trace_ids=1)
    tripped_logs = [
        record.getMessage() for record in caplog.records if "event=span_batch_tripped" in record.getMessage()
    ]
    assert len(tripped_logs) == 2
    assert "skipped_trace_count=0 remaining_trace_count=2 retry_trace_count=1" in tripped_logs[0]
    assert "skipped_trace_count=1 remaining_trace_count=0 retry_trace_count=0" in tripped_logs[1]


def test_circuit_breaker_suspect_medium_traces_retried_individually_and_recovered_without_partial(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 10)
    trace_span_counts: dict[str, int] = {"trace-m1": 6, "trace-m2": 5, "trace-small": 2}
    requested_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        requested_batches.append(list(trace_ids))
        all_rows = [make_flat_span(tid, f"{tid}-{idx}") for tid in trace_ids for idx in range(trace_span_counts[tid])]
        return make_raw_response(all_rows[: kwargs["limit"]])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    fetch_stats = SpanFetchStats()
    with caplog.at_level(logging.WARNING, logger="apm"):
        spans = handler.list_span_by_trace_ids(
            ["trace-m1", "trace-m2", "trace-small"], stats=fetch_stats, end_time=WINDOW_END_S
        )

    # 首批前缀 10 条中 trace-m1(6) 与 trace-m2(4) 均 >= 20%，应先恢复 trace-small 再按原序单查完整恢复两条中等 Trace。
    assert requested_batches == [["trace-m1", "trace-m2", "trace-small"], ["trace-small"], ["trace-m1"], ["trace-m2"]]
    assert Counter(span["trace_id"] for span in spans) == trace_span_counts
    assert fetch_stats == SpanFetchStats(requests=4, partial_batches=0, skipped_trace_ids=0)
    messages = [record.getMessage() for record in caplog.records]
    assert not any("event=span_batch_halved" in msg for msg in messages)
    (tripped_log,) = [msg for msg in messages if "event=span_batch_tripped" in msg]
    assert "skipped_trace_count=0 remaining_trace_count=1 retry_trace_count=2" in tripped_log


def test_round_deadline_stops_isolation_queue_and_enters_fallback(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    page_tids = [f"trace-{i:03d}" for i in range(100)]
    left_half = page_tids[:50]
    right_half = page_tids[50:]
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 50)
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 100)
    queried_batches: list[tuple[list[str], int]] = []
    dispatched_batches: list[list[dict[str, Any]]] = []

    def fake_discover_spans(spans: list[dict[str, Any]], template: Any, is_fallback: bool = False) -> bool:
        if not is_fallback:
            dispatched_batches.append(spans)
        return True

    mocker.patch.object(handler, "_discover_spans", side_effect=fake_discover_spans)

    def query_scroll(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["start_time"] == "9400"
        assert kwargs["end_time"] == "10000"
        return make_scroll_response([{"trace_id": tid} for tid in page_tids], done=True)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        assert kwargs["start_time"] == "1"
        assert kwargs["end_time"] == "10300"
        trace_ids = extract_trace_ids(kwargs)
        offset = kwargs["_from"]
        limit = kwargs["limit"]
        queried_batches.append((trace_ids, offset))

        # 左半批每个 ID 1 条 Span（共 50 条 < 100 上限），右半批每个 ID 2 条 Span（共 100 条触发第二次二分）；
        # 所有单 ID 在前缀中最多 2 条 < 20 条（20% 重 Trace 阈值），确保始终走二分降批而非重 Trace 剔除。
        all_rows = [
            make_flat_span(tid, f"{tid}-s{idx}") for tid in trace_ids for idx in range(1 if tid < "trace-050" else 2)
        ]
        page = all_rows[offset : offset + limit]
        if trace_ids == right_half[:25]:
            # 右半批二分后的左子批第 1 页满页耗时跨过 600s 截止线，续页前触发 round_budget，右子批不再查询。
            elapsed = 605.0
        else:
            elapsed += 50.0
        return make_raw_response(page)

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    assert queried_batches == [
        (page_tids, 0),
        (page_tids, 50),
        (left_half, 0),
        (left_half, 50),
        (right_half, 0),
        (right_half, 50),
        (right_half[:25], 0),
    ]
    assert len(dispatched_batches) == 1
    assert {span["trace_id"] for span in dispatched_batches[0]} == set(left_half)
    discover_env.span_query_cls.return_value.query_group_list.assert_called_once()
    halved_logs = [record.getMessage() for record in caplog.records if "event=span_batch_halved" in record.getMessage()]
    assert len(halved_logs) == 2
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "span_count=50" in summary
    assert "partial_batches=1" in summary
    assert "skipped_trace_ids=50" in summary
    assert "budget_exhausted=True" in summary


def test_discover_enumeration_error_propagates_without_fallback_or_heartbeat(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker
) -> None:
    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=RuntimeError("uq 502 on enum"))

    with pytest.raises(RuntimeError, match="uq 502 on enum"):
        handler.discover()

    discover_env.span_query_cls.return_value.query_group_list.assert_not_called()
    discover_env.heartbeat.assert_not_called()


def test_circuit_breaker_uniform_overflow_halves_batch_and_recovers_all(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 12)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_RATIO", 0.25)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        rows = [make_flat_span(tid, f"{tid}-{i}") for tid in trace_ids for i in range(2)]
        return make_raw_response(rows)

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)
    trace_ids = [f"trace-{i}" for i in range(6)]

    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(trace_ids, stats=fetch_stats, end_time=WINDOW_END_S)

    assert len(spans) == 12
    assert {span["trace_id"] for span in spans} == set(trace_ids)
    # 首批 12 条熔断后二分，左右各 6 条 < limit(2000) 均 1 次请求结束，合计 3 次请求。
    assert fetch_stats == SpanFetchStats(requests=3)


def test_circuit_breaker_single_trace_overflow_marks_partial_and_skips(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 10)
    rows = [make_flat_span("trace-only", f"s-{idx}") for idx in range(10)]
    mocker.patch(QUERY_RAW_TARGET, return_value=make_raw_response(rows))

    fetch_stats = SpanFetchStats()
    with caplog.at_level(logging.WARNING, logger="apm"):
        spans = handler.list_span_by_trace_ids(["trace-only"], stats=fetch_stats, end_time=WINDOW_END_S)

    assert spans == []
    assert fetch_stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=1)
    (tripped_log,) = [
        record.getMessage() for record in caplog.records if "event=span_batch_tripped" in record.getMessage()
    ]
    assert "reason=max_spans" in tripped_log
    assert "skipped_trace_count=1 remaining_trace_count=0" in tripped_log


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
    mocker.patch.object(handler, "PER_ROUND_TRACE_ID_MAX_SIZE", 1)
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


def test_last_slice_buffered_tail_batch_at_round_deadline_marks_budget_exhausted(
    handler: TopoHandler, discover_env: SimpleNamespace, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    handler.TRACE_ID_SCAN_SLICES = 5
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed
    mono_clock.time.side_effect = lambda: 10_000 + int(elapsed)

    first_batch_ids = [f"last-{i:03d}" for i in range(100)]
    scroll_calls = 0

    def query_scroll(**_kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, scroll_calls
        scroll_calls += 1
        # 前 4 个切片均为空页立即结束。
        if scroll_calls <= 4:
            return make_scroll_response([], done=True)
        # 末片第 1 页下发满 100 个 ID（sample_sent=True）。
        if scroll_calls == 5:
            return make_scroll_response([{"trace_id": tid} for tid in first_batch_ids], done=False)
        # 末片第 2 页仅新增 1 个 ID，不足 100 被暂存到 batch。
        if scroll_calls == 6:
            return make_scroll_response([{"trace_id": "last-tail"}], done=False)
        # 末片第 3 页返回空页 done=True，且耗时恰好抵达整轮 round_deadline。
        elapsed = float(handler.ROUND_BUDGET_SECONDS)
        return make_scroll_response([], done=True)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = extract_trace_ids(kwargs)
        return make_raw_response([make_flat_span(tid, f"{tid}-s1") for tid in trace_ids])

    mocker.patch(QUERY_RAW_SCROLL_TARGET, side_effect=query_scroll)
    mocked_raw = mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    # 缓存尾批因到达 round_deadline 未被下发，但必须标记 budget_exhausted=True 并返回部分失败。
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


def test_fetch_span_batch_checks_round_deadline_before_continuation_page(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 1)
    elapsed = 596.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += 5.0
        return make_raw_response([make_flat_span("trace-only", "s-1")])

    mocked_query = mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    # 第 1 页满页返回且越过 600.0 s 截止线，续页前必须拦截为 round_budget 并标记预算耗尽。
    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(
        ["trace-only"], stats=fetch_stats, end_time=WINDOW_END_S, round_deadline=600.0
    )

    mocked_query.assert_called_once()
    assert spans == []
    assert fetch_stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=1, budget_exhausted=True)


@pytest.mark.parametrize("page_mode", ["short", "empty"])
def test_fetch_span_batch_completed_short_or_empty_page_at_round_deadline_completes_cleanly(
    handler: TopoHandler, mocker, page_mode: str
) -> None:
    mocker.patch.object(handler, "SPAN_PAGE_SIZE", 2 if page_mode == "short" else 1)
    elapsed = 596.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        if kwargs["_from"] == 0:
            if page_mode == "short":
                elapsed = 601.0
            return make_raw_response([make_flat_span("trace-only", "s-1")])
        elapsed = 601.0
        return make_raw_response([])

    mocker.patch(QUERY_RAW_TARGET, side_effect=query_raw)

    fetch_stats = SpanFetchStats()
    recovered = handler.list_span_by_trace_ids(
        ["trace-only"], stats=fetch_stats, end_time=WINDOW_END_S, round_deadline=600.0
    )
    assert [span["span_id"] for span in recovered] == ["s-1"]
    assert fetch_stats.budget_exhausted is False


@pytest.mark.parametrize("current_time", [600.0, 601.0])
def test_list_span_by_trace_ids_checks_round_deadline_before_first_request(
    handler: TopoHandler,
    mocker,
    current_time: float,
) -> None:
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = current_time
    query_raw = mocker.patch(QUERY_RAW_TARGET)

    fetch_stats = SpanFetchStats()
    spans = handler.list_span_by_trace_ids(["trace-a"], stats=fetch_stats, end_time=WINDOW_END_S, round_deadline=600.0)

    query_raw.assert_not_called()
    assert spans == []
    assert fetch_stats == SpanFetchStats(requests=0, partial_batches=1, skipped_trace_ids=1, budget_exhausted=True)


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

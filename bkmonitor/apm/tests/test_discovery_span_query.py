from contextlib import closing
from types import SimpleNamespace
from unittest.mock import call

import pytest
from elasticsearch.exceptions import ConnectionTimeout

from apm.core.discover.base import TopoHandler, TracePageStats


def response(sources, scroll_id=None):
    result = {"hits": {"hits": [{"_source": source} for source in sources]}}
    if scroll_id is not None:
        result["_scroll_id"] = scroll_id
    return result


@pytest.fixture
def handler(mocker):
    instance = object.__new__(TopoHandler)
    instance.bk_biz_id = 2
    instance.app_name = "test-app"
    instance.datasource = SimpleNamespace(es_client=mocker.Mock(), result_table_id="2_trace.test")
    instance.TRACE_ID_SCAN_SLICES = 1
    mocker.patch("apm.core.discover.base.constants.DISCOVER_BATCH_SIZE", 2)
    return instance


def query(handler):
    return handler.list_span_by_trace_ids(["trace-a", "trace-b"], 3, "trace-index")


@pytest.mark.parametrize("processing_s,budget_exhausted", [(60, False), (598, True)])
@pytest.mark.parametrize("shared", [False, True])
def test_trace_id_scan_uses_one_fixed_window(handler, mocker, processing_s, budget_exhausted, shared):
    elapsed = 0
    end_ms = 1_000_123
    clock = mocker.patch("apm.core.discover.base.time")
    clock.time_ns.return_value = end_ms * 1_000_000
    clock.monotonic.side_effect = lambda: elapsed
    client = handler.datasource.es_client
    handler.PER_ROUND_TRACE_ID_MAX_SIZE = 1
    handler.datasource.result_table_id = "apm_global.shared_trace" if shared else "2_trace.test"

    def search(index, body, scroll, request_timeout):
        nonlocal elapsed
        assert (index, scroll, request_timeout) == ("trace-index", "600s", 60)
        filters = [{"range": {"time": {"gte": end_ms - 600_000, "lt": end_ms, "format": "epoch_millis"}}}]
        if shared:
            filters.extend([{"term": {"bk_biz_id": 2}}, {"term": {"app_name": "test-app"}}])
        assert body == {
            "size": 20,
            "_source": ["trace_id"],
            "sort": ["_doc"],
            "query": {"bool": {"filter": filters}},
        }
        elapsed += 2
        return response([{"trace_id": "A"}], "cursor-0")

    def scroll(scroll_id, scroll, request_timeout):
        nonlocal elapsed
        assert (scroll, request_timeout) == (f"{600 - elapsed}s", 60)
        elapsed += 2
        if scroll_id == "cursor-0":
            return response([{"trace_id": "B"}], "cursor-1")
        return response([], "cursor-2")

    client.search.side_effect = search
    client.scroll.side_effect = scroll
    stats = TracePageStats()
    with closing(handler.list_trace_ids("trace-index", stats, 20)) as pages:
        assert next(pages) == ["A"]
        elapsed += processing_s
        assert list(pages) == ([] if budget_exhausted else [["B"]])

    client.search.assert_called_once()
    clock.time_ns.assert_called_once()
    assert client.scroll.call_count == (0 if budget_exhausted else 2)
    client.clear_scroll.assert_called_once_with(
        scroll_id="cursor-0" if budget_exhausted else "cursor-2", request_timeout=1
    )
    assert stats == TracePageStats(
        requests=1 if budget_exhausted else 3,
        query_duration_s=2 if budget_exhausted else 6,
        scanned_hits=1 if budget_exhausted else 2,
        budget_exhausted=budget_exhausted,
    )


@pytest.mark.parametrize("limit,expected,scrolled", [(3, [["A"], ["B", "C"]], 2), (10, [["A"], ["B", "C"], ["D"]], 3)])
def test_trace_id_scan_deduplicates_across_pages_before_counting_limit(handler, mocker, limit, expected, scrolled):
    client = handler.datasource.es_client
    mocker.patch("apm.core.discover.base.time.monotonic", return_value=0)
    handler.PER_ROUND_TRACE_ID_MAX_SIZE = 2
    handler.TRACE_ID_MAX_SIZE = limit
    client.search.return_value = response([{"trace_id": "A"}, {"trace_id": ""}, {}], "cursor-0")
    client.scroll.side_effect = [
        response([{"trace_id": "A"}, {"trace_id": "B"}], "cursor-1"),
        response([{"trace_id": "B"}, {"trace_id": "C"}, {"trace_id": "D"}], "cursor-2"),
        response([]),
    ]

    stats = TracePageStats()
    assert list(handler.list_trace_ids("trace-index", stats, 10000)) == expected

    assert client.search.call_args.kwargs["body"]["size"] == handler.TRACE_ID_SCAN_PAGE_SIZE
    assert client.scroll.call_args_list == [
        call(scroll_id=f"cursor-{i}", scroll="600s", request_timeout=60) for i in range(scrolled)
    ]
    client.clear_scroll.assert_called_once_with(scroll_id="cursor-2", request_timeout=1)
    assert stats.limit_reached is (limit == 3)
    assert stats.scanned_hits == 8


@pytest.mark.parametrize(
    "next_page",
    [RuntimeError("scroll failed"), {"timed_out": True, "_scroll_id": "cursor-1"}, {"_shards": {"failed": 1}}],
)
def test_trace_id_scan_failure_releases_latest_cursor(handler, next_page):
    client = handler.datasource.es_client
    client.search.return_value = response([{"trace_id": "A"}], "cursor-0")
    if isinstance(next_page, Exception):
        client.scroll.side_effect = next_page
    else:
        client.scroll.return_value = next_page
    client.clear_scroll.side_effect = RuntimeError("clear failed")
    with pytest.raises(RuntimeError, match="scroll failed" if isinstance(next_page, Exception) else "partial results"):
        list(handler.list_trace_ids("trace-index", TracePageStats(), 10000))
    cursor = next_page.get("_scroll_id", "cursor-0") if isinstance(next_page, dict) else "cursor-0"
    client.clear_scroll.assert_called_once_with(scroll_id=cursor, request_timeout=1)


def test_trace_id_scan_releases_cursor_when_consumer_stops(handler):
    client = handler.datasource.es_client
    handler.PER_ROUND_TRACE_ID_MAX_SIZE = 1
    client.search.return_value = response([{"trace_id": "A"}], "cursor-0")
    with closing(handler.list_trace_ids("trace-index", TracePageStats(), 10000)) as pages:
        assert next(pages) == ["A"]
    client.scroll.assert_not_called()
    client.clear_scroll.assert_called_once_with(scroll_id="cursor-0", request_timeout=1)


def test_trace_id_scan_releases_cursor_when_empty(handler):
    client = handler.datasource.es_client
    client.search.return_value = response([], "cursor-0")
    assert list(handler.list_trace_ids("trace-index", TracePageStats(), 10000)) == []
    client.scroll.assert_not_called()
    client.clear_scroll.assert_called_once_with(scroll_id="cursor-0", request_timeout=1)


@pytest.mark.parametrize("end_ms,first", [(3_000_123, 0), (3_120_123, 1), (3_600_123, 1)])
def test_busy_slice_cannot_consume_other_slices_quota(handler, mocker, end_ms, first):
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = 0
    clock.time_ns.return_value = end_ms * 1_000_000
    handler.TRACE_ID_SCAN_SLICES = 5
    handler.TRACE_ID_MAX_SIZE = 10
    window_start_ms = end_ms - handler.TRACE_ID_LOOKBACK_MS
    client = handler.datasource.es_client
    visited = []

    def search(index, body, request_timeout, scroll):
        bounds = body["query"]["bool"]["filter"][0]["range"]["time"]
        slice_index, remainder = divmod(bounds["gte"] - window_start_ms, 120_000)
        assert not remainder and bounds["lt"] == bounds["gte"] + 120_000
        assert client.clear_scroll.call_count == len(visited)
        visited.append(slice_index)
        return response(
            [{"trace_id": trace} for trace in ["shared", f"a{slice_index}", f"b{slice_index}", f"c{slice_index}"]],
            f"slice-{slice_index}",
        )

    client.search.side_effect = search
    stats = TracePageStats()
    batches = list(handler.list_trace_ids("trace-index", stats, 10000))
    assert visited == [(first + offset) % 5 for offset in range(5)]
    assert batches == [["shared", f"a{first}"], *([f"a{i}", f"b{i}"] for i in visited[1:])]
    assert sum(map(len, batches)) == handler.TRACE_ID_MAX_SIZE
    assert stats.limit_reached and not stats.budget_exhausted
    client.scroll.assert_not_called()
    assert client.clear_scroll.call_args_list == [call(scroll_id=f"slice-{i}", request_timeout=1) for i in visited]


def test_slow_slice_does_not_prevent_later_slices_from_sampling(handler, mocker):
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed
    clock.time_ns.return_value = 3_000_123_000_000
    handler.TRACE_ID_SCAN_SLICES = 5
    handler.TRACE_ID_CHUNK_MAX_DURATION = 40
    client = handler.datasource.es_client
    client.search.side_effect = [
        response([{"trace_id": "busy"}] * 5, "slice-0"),
        response([{"trace_id": "later"}], "slice-1"),
        response([], "slice-2"),
        response([], "slice-3"),
        response([], "slice-4"),
    ]

    def scroll(scroll_id, request_timeout, scroll):
        nonlocal elapsed
        assert (request_timeout, scroll) == (8, "8s")
        if scroll_id == "slice-0":
            elapsed += request_timeout
            raise ConnectionTimeout("TIMEOUT", "slice timeout")
        return response([], "slice-1-end")

    client.scroll.side_effect = scroll
    stats = TracePageStats()
    assert list(handler.list_trace_ids("trace-index", stats, 10000)) == [["busy"], ["later"]]
    assert client.search.call_count == 5 and stats.budget_exhausted
    assert client.clear_scroll.call_args_list[:2] == [
        call(scroll_id="slice-0", request_timeout=1),
        call(scroll_id="slice-1-end", request_timeout=1),
    ]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_short_page_does_not_create_scroll(handler, count):
    sources = [{"span_id": str(i), "attributes": {"custom": i}} for i in range(count)]
    client = handler.datasource.es_client
    client.search.return_value = response(sources)

    assert query(handler) == sources
    client.search.assert_called_once_with(
        index="trace-index",
        body={"query": {"bool": {"must": [{"terms": {"trace_id": ["trace-a", "trace-b"]}}]}}, "size": 3},
    )
    client.scroll.assert_not_called()
    client.clear_scroll.assert_not_called()


def test_existing_direct_query_branch_keeps_its_page_size(handler):
    client = handler.datasource.es_client
    sources = [{"span_id": str(i)} for i in range(4)]
    client.search.return_value = response(sources)
    assert handler.list_span_by_trace_ids(["trace-a", "trace-b"], 5, "trace-index") == sources
    assert client.search.call_args.kwargs["body"]["size"] == 4
    assert "scroll" not in client.search.call_args.kwargs
    client.search.assert_called_once()
    client.scroll.assert_not_called()
    client.clear_scroll.assert_not_called()


@pytest.mark.parametrize("page_sizes", [(3,), (3, 1), (3, 3, 2)])
def test_full_probe_restarts_with_complete_scroll_snapshot(handler, page_sizes):
    client = handler.datasource.es_client
    sources = [{"span_id": str(i), "attributes": {"value": i}} for i in range(sum(page_sizes))]
    pages = []
    start = 0
    for count in page_sizes:
        pages.append(sources[start : start + count])
        start += count
    # 两次 search 之间的数据可以变化，结果只能来自完整的 scroll 快照。
    client.search.side_effect = [response([{"span_id": "probe"}] * 3), response(pages[0], "cursor-0")]
    client.scroll.side_effect = [response(page, f"cursor-{i}") for i, page in enumerate([*pages[1:], []], start=1)]

    assert query(handler) == sources
    assert client.search.call_count == 2
    first, second = client.search.call_args_list
    assert second.kwargs == {**first.kwargs, "scroll": "5m"}
    assert client.scroll.call_args_list == [call(scroll_id=f"cursor-{i}", scroll="5m") for i in range(len(pages))]
    client.clear_scroll.assert_called_once_with(scroll_id=f"cursor-{len(pages)}")


def test_scroll_without_replacement_id_cleans_last_known_cursor(handler):
    client = handler.datasource.es_client
    sources = [{"span_id": str(i)} for i in range(3)]
    client.search.side_effect = [response(sources), response(sources, "cursor-0")]
    client.scroll.return_value = response([])
    assert query(handler) == sources
    client.clear_scroll.assert_called_once_with(scroll_id="cursor-0")


@pytest.mark.parametrize("shared", [False, True])
def test_probe_and_scroll_keep_same_application_guard_and_full_source(handler, shared):
    handler.datasource.result_table_id = "apm_global.shared_trace" if shared else "2_trace.test"
    client = handler.datasource.es_client
    sources = [{"span_id": str(i)} for i in range(3)]
    client.search.side_effect = [response(sources), response(sources, "cursor-0")]
    client.scroll.return_value = response([], "cursor-1")
    query(handler)
    for request in client.search.call_args_list:
        body = request.kwargs["body"]
        assert set(body) == {"query", "size"}
        assert body["size"] == 3
        assert body["query"]["bool"]["must"] == [{"terms": {"trace_id": ["trace-a", "trace-b"]}}]
        assert body["query"]["bool"].get("filter", []) == (
            [{"term": {"bk_biz_id": 2}}, {"term": {"app_name": "test-app"}}] if shared else []
        )


@pytest.mark.parametrize("stage", ["probe_search", "probe_hits", "probe_source", "scroll_search"])
def test_failure_before_cursor_does_not_attempt_clear(handler, stage):
    client = handler.datasource.es_client
    failure = RuntimeError("search failed")
    if stage == "probe_search":
        client.search.side_effect = failure
    elif stage == "probe_hits":
        client.search.return_value = {}
    elif stage == "probe_source":
        client.search.return_value = {"hits": {"hits": [{}]}}
    else:
        client.search.side_effect = [response([{}] * 3), failure]

    with pytest.raises(RuntimeError if stage.endswith("search") else KeyError) as raised:
        query(handler)
    if stage.endswith("search"):
        assert raised.value is failure
    client.clear_scroll.assert_not_called()


@pytest.mark.parametrize("stage", ["initial_hits", "initial_source", "scroll", "next_hits", "next_source"])
@pytest.mark.parametrize("clear_fails", [False, True])
def test_query_or_parse_failure_clears_latest_cursor_without_masking_error(handler, stage, clear_fails):
    client = handler.datasource.es_client
    sources = [{"span_id": str(i)} for i in range(3)]
    first_scroll = response(sources, "cursor-0")
    failure = RuntimeError("scroll failed")
    last_cursor = "cursor-0"
    if stage == "initial_hits":
        first_scroll = {"_scroll_id": "cursor-0"}
    elif stage == "initial_source":
        first_scroll["hits"]["hits"] = [{}]
    elif stage == "scroll":
        client.scroll.side_effect = failure
    else:
        last_cursor = "cursor-1"
        client.scroll.return_value = {"_scroll_id": "cursor-1"}
        if stage == "next_source":
            client.scroll.return_value["hits"] = {"hits": [{}]}
    client.search.side_effect = [response(sources), first_scroll]
    if clear_fails:
        client.clear_scroll.side_effect = ValueError("clear failed")

    with pytest.raises(RuntimeError if stage == "scroll" else KeyError) as raised:
        query(handler)
    if stage == "scroll":
        assert raised.value is failure
    client.clear_scroll.assert_called_once_with(scroll_id=last_cursor)


def test_clear_failure_after_success_remains_a_failure(handler):
    client = handler.datasource.es_client
    sources = [{"span_id": str(i)} for i in range(3)]
    client.search.side_effect = [response(sources), response(sources, "cursor-0")]
    client.scroll.return_value = response([], "cursor-1")
    failure = RuntimeError("clear failed")
    client.clear_scroll.side_effect = failure
    with pytest.raises(RuntimeError) as raised:
        query(handler)
    assert raised.value is failure
    client.clear_scroll.assert_called_once_with(scroll_id="cursor-1")

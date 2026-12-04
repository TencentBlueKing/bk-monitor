import json
import logging
from datetime import datetime as real_datetime
from types import SimpleNamespace
from typing import Any

import fakeredis
import pytest

from apm.constants import ApmCacheType
from apm.core.discover.base import SpanFetchStats, TopoHandler, TracePageStats
from apm.core.handlers.apm_cache_handler import ApmCacheHandler
from apm.models import ApmTopoDiscoverRule
from apm.utils.base import encoded_json_bytes

WINDOW_END_US = 1_796_028_006_420_843
EXCLUSIVE_TABLE = "2_bkapm.trace_demo"
SHARED_TABLE = "apm_global.shared_trace_0002"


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


def make_enum_response(
    trace_ids: list[str],
    *,
    table_id: str = EXCLUSIVE_TABLE,
    search_after: list[Any] | None = None,
    status: dict[str, Any] | None = None,
    include_options: bool = True,
) -> dict[str, Any]:
    option: dict[str, Any] = {"from": 0}
    if search_after is not None:
        option["search_after"] = search_after
    return {
        "done": False,
        "status": status,
        "result_table_id": [table_id],
        "result_table_options": {f"{table_id}|3": option} if include_options else {},
        "list": [{"trace_id": trace_id} for trace_id in trace_ids],
        "total": len(trace_ids),
    }


def make_scroll_response(
    rows: list[dict[str, Any]],
    *,
    table_id: str = EXCLUSIVE_TABLE,
    scroll_id: str | None = "scroll-cursor-1",
    status: dict[str, Any] | None = None,
    result_table_id: list[str] | None = None,
    result_table_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if result_table_options is None:
        option: dict[str, Any] = {"from": 0}
        if scroll_id is not None:
            option["scroll_id"] = scroll_id
        result_table_options = {f"{table_id}|3": option}
    return {
        "done": False,
        "status": status,
        "result_table_id": [table_id] if result_table_id is None else result_table_id,
        "result_table_options": result_table_options,
        "list": rows,
        "total": len(rows),
    }


def make_flat_span(
    trace_id: str,
    span_id: str,
    *,
    service_name: str = "collector",
    kind: int = 2,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "bk_biz_id": "2",
        "app_name": "demo",
        "trace_id": trace_id,
        "span_id": span_id,
        "parent_span_id": "",
        "kind": kind,
        "span_name": "GET /healthz",
        "start_time": WINDOW_END_US - 20_000,
        "end_time": WINDOW_END_US - 10_000,
        "elapsed_time": 10_000,
        "status.code": 0,
        "status.message": "",
        "links": [],
        "trace_state": "",
        "resource.service.name": service_name,
        "__index": "v2_2_bkapm_trace_demo_20261202_0",
        "__doc_id": f"doc-{span_id}",
        "_time": WINDOW_END_US - 10_000,
    }
    if extra:
        row.update(extra)
    return row


@pytest.fixture
def handler(mocker) -> TopoHandler:
    instance = object.__new__(TopoHandler)
    instance.bk_biz_id = 2
    instance.app_name = "demo"
    instance.task_id = "task-1"
    instance.datasource = SimpleNamespace(result_table_id=EXCLUSIVE_TABLE, retention=7)
    mocker.patch("apm.core.discover.base.bk_biz_id_to_bk_tenant_id", return_value="system")
    mocker.patch("apm.core.discover.base.bk_biz_id_to_space_uid", return_value="bkcc__2")
    mocker.patch.object(ApmTopoDiscoverRule, "get_application_rule", return_value=[])
    return instance


@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("processing_s,budget_exhausted", [(60, False), (596, True)])
def test_list_trace_ids_uses_fixed_window_search_after_and_round_budget(
    handler: TopoHandler, mocker, shared: bool, processing_s: int, budget_exhausted: bool
) -> None:
    table_id = SHARED_TABLE if shared else EXCLUSIVE_TABLE
    handler.datasource.result_table_id = table_id
    elapsed = 0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.time_ns.side_effect = lambda: (WINDOW_END_US + elapsed * 1_000_000) * 1_000
    clock.monotonic.side_effect = lambda: elapsed

    responses = [
        make_enum_response(["trace-a"], table_id=table_id, search_after=["trace-a"]),
        make_enum_response(["trace-b"], table_id=table_id, search_after=["trace-b"]),
        make_enum_response([], table_id=table_id),
    ]
    call_index = 0

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, call_index
        assert kwargs["start_time"] == str(WINDOW_END_US - TopoHandler.TRACE_ID_LOOKBACK_US)
        assert kwargs["end_time"] == str(WINDOW_END_US - 1)
        assert kwargs["not_time_align"] is True
        assert kwargs["is_search_after"] is True
        assert kwargs["order_by"] == ["trace_id"]
        assert kwargs["limit"] == TopoHandler.TRACE_ID_PAGE_SIZE
        assert kwargs["space_uid"] == "bkcc__2"
        query_item = kwargs["query_list"][0]
        assert query_item["data_source"] == "bkapm"
        assert query_item["table_id"] == table_id
        assert query_item["collapse"] == {"field": "trace_id"}
        assert query_item["keep_columns"] == ["trace_id"]
        field_list = query_item["conditions"]["field_list"]
        assert {"field_name": "trace_id", "value": [""], "op": "existed"} in field_list
        if shared:
            assert {"field_name": "bk_biz_id", "value": ["2"], "op": "eq"} in field_list
            assert {"field_name": "app_name", "value": ["demo"], "op": "eq"} in field_list
        else:
            assert len(field_list) == 1
        if call_index == 0:
            assert "result_table_options" not in kwargs
        else:
            prev_cursor = "trace-a" if call_index == 1 else "trace-b"
            assert kwargs["result_table_options"] == {f"{table_id}|3": {"from": 0, "search_after": [prev_cursor]}}
        response = responses[call_index]
        call_index += 1
        elapsed += 2
        return response

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    stats = TracePageStats()
    pages = handler.list_trace_ids(stats, window_end_us=WINDOW_END_US)

    assert next(pages) == ["trace-a"]
    elapsed += processing_s
    assert list(pages) == ([] if budget_exhausted else [["trace-b"]])
    assert stats == TracePageStats(
        requests=2 if budget_exhausted else 3,
        query_duration_s=4 if budget_exhausted else 6,
        budget_exhausted=budget_exhausted,
    )


def test_list_trace_ids_rejects_error_status_and_invalid_cursor(handler: TopoHandler, mocker) -> None:
    query_raw = mocker.patch("apm.core.discover.base.api.unify_query.query_raw")

    # HTTP 200 但 status 非空必须判失败。
    query_raw.return_value = make_enum_response(
        [], status={"code": "SPACE_TABLE_ID_FIELD_IS_NOT_EXISTS", "message": "missing table"}
    )
    with pytest.raises(RuntimeError, match="error status"):
        list(handler.list_trace_ids(TracePageStats(), window_end_us=WINDOW_END_US))

    # 非空枚举页缺少 search_after 游标必须判失败。
    query_raw.return_value = make_enum_response(["trace-a"], search_after=None)
    with pytest.raises(RuntimeError, match="without advancing cursor"):
        list(handler.list_trace_ids(TracePageStats(), window_end_us=WINDOW_END_US))

    # 非空枚举页游标未推进必须判失败，避免死循环。
    query_raw.side_effect = [
        make_enum_response(["trace-a"], search_after=["trace-a"]),
        make_enum_response(["trace-a"], search_after=["trace-a"]),
    ]
    with pytest.raises(RuntimeError, match="without advancing cursor"):
        list(handler.list_trace_ids(TracePageStats(), window_end_us=WINDOW_END_US))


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
    assert "attributes" not in regular_fields
    assert "events" not in regular_fields
    assert "resource" in regular_fields
    assert "status" in regular_fields
    assert "links" in regular_fields
    assert "attributes.http.method" in regular_fields
    assert "attributes.trpc.namespace" in regular_fields
    assert "attributes.gen_ai.operation.name" in regular_fields
    assert "attributes.gen_ai.span.kind" in regular_fields
    assert "attributes.langfuse.observation.type" in regular_fields
    assert "attributes.custom.cluster" in regular_fields
    assert "attributes.http.route" in regular_fields
    assert "resource.k8s.bcs.cluster.id" not in regular_fields
    assert "status.code" not in regular_fields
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
@pytest.mark.parametrize("retention,expected_days", [(3, 3), (None, 7)])
def test_list_span_by_trace_ids_scrolls_to_empty_page_and_restores_empty_attributes(
    handler: TopoHandler, mocker, shared: bool, retention: int | None, expected_days: int
) -> None:
    table_id = SHARED_TABLE if shared else EXCLUSIVE_TABLE
    handler.datasource = SimpleNamespace(result_table_id=table_id, retention=retention)
    page1_rows = [
        make_flat_span("trace-a", "span-1", service_name="collector"),
        make_flat_span(
            "trace-a",
            "span-2",
            service_name="query",
            extra={"attributes.http.method": "GET", "attributes.db.system": "mysql"},
        ),
    ]
    page2_rows = [
        make_flat_span("trace-b", "span-3", service_name="collector", extra={"attributes.rpc.system": "grpc"})
    ]
    query_raw = mocker.patch(
        "apm.core.discover.base.api.unify_query.query_raw",
        side_effect=[
            make_scroll_response(page1_rows, table_id=table_id, scroll_id="scroll-1"),
            make_scroll_response(page2_rows, table_id=table_id, scroll_id="scroll-2"),
            make_scroll_response([], table_id=table_id, scroll_id="scroll-2"),
        ],
    )
    stats = SpanFetchStats()

    spans = handler.list_span_by_trace_ids(["trace-a", "trace-b"], window_end_us=WINDOW_END_US, stats=stats)

    assert len(spans) == 3
    assert [span["span_id"] for span in spans] == ["span-1", "span-2", "span-3"]
    # 无命中 attributes 子键的 Span 补空字典，避免下游 KeyError。
    assert spans[0]["attributes"] == {}
    assert spans[0]["resource"] == {"service.name": "collector"}
    assert spans[0]["status"] == {"code": 0, "message": ""}
    assert "__index" not in spans[0]
    assert "_meta" not in spans[0]
    assert spans[1]["attributes"] == {"http.method": "GET", "db.system": "mysql"}
    assert stats == SpanFetchStats(requests=3, partial_batches=0, skipped_trace_ids=0)

    assert query_raw.call_count == 3
    first_kwargs = query_raw.call_args_list[0].kwargs
    assert first_kwargs["start_time"] == str(WINDOW_END_US - expected_days * 86_400_000_000)
    assert first_kwargs["end_time"] == str(WINDOW_END_US - 1)
    assert first_kwargs["limit"] == TopoHandler.SPAN_SCROLL_PAGE_SIZE
    assert first_kwargs["scroll"] == TopoHandler.SPAN_SCROLL_TTL
    assert first_kwargs["order_by"] == []
    assert first_kwargs["not_time_align"] is True
    assert "result_table_options" not in first_kwargs
    query_item = first_kwargs["query_list"][0]
    assert query_item["table_id"] == table_id
    field_list = query_item["conditions"]["field_list"]
    assert {"field_name": "trace_id", "value": ["trace-a", "trace-b"], "op": "eq"} in field_list
    if shared:
        assert {"field_name": "bk_biz_id", "value": ["2"], "op": "eq"} in field_list
        assert {"field_name": "app_name", "value": ["demo"], "op": "eq"} in field_list
    assert query_raw.call_args_list[1].kwargs["result_table_options"] == {
        f"{table_id}|3": {"from": 0, "scroll_id": "scroll-1"}
    }
    assert query_raw.call_args_list[2].kwargs["result_table_options"] == {
        f"{table_id}|3": {"from": 0, "scroll_id": "scroll-2"}
    }


def test_list_span_by_trace_ids_empty_input_skips_query(handler: TopoHandler, mocker) -> None:
    query_raw = mocker.patch("apm.core.discover.base.api.unify_query.query_raw")
    stats = SpanFetchStats()

    assert handler.list_span_by_trace_ids([], window_end_us=WINDOW_END_US, stats=stats) == []
    query_raw.assert_not_called()
    assert stats == SpanFetchStats()


@pytest.mark.parametrize(
    "side_effect",
    [
        [make_scroll_response([], status={"code": "PARTIAL", "message": "shard failed"})],
        [make_scroll_response([], result_table_options={})],
        [make_scroll_response([], result_table_id=[])],
        [make_scroll_response([make_flat_span("trace-a", "span-1")], scroll_id=None)],
        [
            make_scroll_response([make_flat_span("trace-a", "span-1")], scroll_id="scroll-1"),
            RuntimeError("scroll failed"),
        ],
    ],
)
def test_list_span_by_trace_ids_discards_incomplete_scroll_and_marks_partial(
    handler: TopoHandler, mocker, side_effect: list[Any]
) -> None:
    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=side_effect)
    stats = SpanFetchStats()

    spans = handler.list_span_by_trace_ids(["trace-a", "trace-b"], window_end_us=WINDOW_END_US, stats=stats)

    assert spans == []
    assert stats.partial_batches == 1
    assert stats.skipped_trace_ids == 2


def test_circuit_breaker_max_spans_isolates_heavy_trace_and_recovers_normal(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 10)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_SPANS", 5)
    requested_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        has_cursor = "result_table_options" in kwargs
        if not has_cursor:
            requested_batches.append(list(trace_ids))
        if "trace-giant" in trace_ids:
            rows = [make_flat_span("trace-giant", f"g-{i}") for i in range(8)] + [
                make_flat_span("trace-a", "a-1"),
                make_flat_span("trace-b", "b-1"),
            ]
            return make_scroll_response(rows, scroll_id="scroll-giant")
        if has_cursor:
            return make_scroll_response([], scroll_id="scroll-ok")
        rows = [make_flat_span(tid, f"{tid}-1") for tid in trace_ids]
        return make_scroll_response(rows, scroll_id="scroll-ok")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    stats = SpanFetchStats()

    with caplog.at_level(logging.WARNING, logger="apm"):
        spans = handler.list_span_by_trace_ids(
            ["trace-a", "trace-giant", "trace-b"], window_end_us=WINDOW_END_US, stats=stats
        )

    assert [span["trace_id"] for span in spans] == ["trace-a", "trace-b"]
    # 直接剔除高占比重 Trace，仅重查其余正常 ID。
    assert requested_batches == [["trace-a", "trace-giant", "trace-b"], ["trace-a", "trace-b"]]
    assert stats == SpanFetchStats(requests=3, partial_batches=1, skipped_trace_ids=1)
    (tripped_log,) = [
        record.getMessage() for record in caplog.records if "event=span_batch_tripped" in record.getMessage()
    ]
    assert "skipped_trace_count=1 remaining_trace_count=2" in tripped_log


def test_circuit_breaker_max_bytes_isolates_heavy_trace_and_recovers_normal(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_BYTES", 2500)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_SPANS", 2000)
    requested_batches: list[list[str]] = []

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        has_cursor = "result_table_options" in kwargs
        if not has_cursor:
            requested_batches.append(list(trace_ids))
        if "trace-heavy-links" in trace_ids:
            heavy_payload = "x" * 700
            rows = [
                make_flat_span("trace-heavy-links", "h-1", extra={"resource.custom.text": heavy_payload}),
                make_flat_span("trace-heavy-links", "h-2", extra={"resource.custom.text": heavy_payload}),
                make_flat_span("trace-normal", "n-1"),
            ]
            return make_scroll_response(rows, scroll_id="scroll-bytes")
        if has_cursor:
            return make_scroll_response([], scroll_id="scroll-clean")
        return make_scroll_response([make_flat_span("trace-normal", "n-1")], scroll_id="scroll-clean")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    stats = SpanFetchStats()

    spans = handler.list_span_by_trace_ids(
        ["trace-normal", "trace-heavy-links"], window_end_us=WINDOW_END_US, stats=stats
    )

    assert [span["trace_id"] for span in spans] == ["trace-normal"]
    # max_bytes 按字节占比剔除 trace-heavy-links，并重查挽回 trace-normal。
    assert requested_batches == [["trace-normal", "trace-heavy-links"], ["trace-normal"]]
    assert stats == SpanFetchStats(requests=3, partial_batches=1, skipped_trace_ids=1)


def test_circuit_breaker_all_heavy_traces_skipped_directly(handler: TopoHandler, mocker) -> None:
    # 场景 1：5 个各约 7 KiB 的 Trace 合计超 32 KiB，字节占比均为 20%，全部直接跳过。
    mocker.patch.object(handler, "SPAN_BATCH_MAX_BYTES", 32 * 1024)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_SPANS", 2000)
    payload_7k = "x" * (7 * 1024)

    def query_raw_bytes(**kwargs: Any) -> dict[str, Any]:
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        if "result_table_options" in kwargs:
            return make_scroll_response([], scroll_id="scroll-7k")
        rows = [make_flat_span(tid, f"{tid}-1", extra={"resource.custom.text": payload_7k}) for tid in trace_ids]
        return make_scroll_response(rows, scroll_id="scroll-7k")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw_bytes)
    byte_stats = SpanFetchStats()
    byte_tids = [f"trace-7k-{i}" for i in range(5)]
    byte_spans = handler.list_span_by_trace_ids(byte_tids, window_end_us=WINDOW_END_US, stats=byte_stats)

    assert byte_spans == []
    assert byte_stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=5)

    # 场景 2：5 个各 4 条 Span 的 Trace 合计触及 20 条上限，占比均为 20% 且达条数阈值，全部直接跳过。
    mocker.patch.object(handler, "SPAN_BATCH_MAX_BYTES", 32 * 1024 * 1024)
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 20)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_SPANS", 2)

    def query_raw_spans(**kwargs: Any) -> dict[str, Any]:
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        if "result_table_options" in kwargs:
            return make_scroll_response([], scroll_id="scroll-4s")
        rows = [make_flat_span(tid, f"{tid}-{idx}") for tid in trace_ids for idx in range(4)]
        return make_scroll_response(rows, scroll_id="scroll-4s")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw_spans)
    span_stats = SpanFetchStats()
    span_tids = [f"trace-4s-{i}" for i in range(5)]
    recovered = handler.list_span_by_trace_ids(span_tids, window_end_us=WINDOW_END_US, stats=span_stats)

    assert recovered == []
    assert span_stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=5)


def test_encoded_json_bytes_matches_compact_utf8_json_and_trips_escaped_payload(handler: TopoHandler, mocker) -> None:
    samples: list[dict[str, Any]] = [
        {
            "trace_id": "trace-exact",
            "span_id": "span-exact",
            "start_time": 1_796_027_406_420_843,
            "end_time": 1_796_028_006_420_842,
            "kind": 2,
            "ok": True,
            "err": False,
            "none_val": None,
            "ratio": 0.125,
            "text": '中文"转义\\\n\r\t\x00\x1f',
            "nested": [{"k": [1, -9876543210123456, ""]}, {}, []],
        },
        {
            "trace_id": "trace-chunked",
            "resource.custom.text": "\n" * 70_000,
        },
    ]
    for sample in samples:
        expected = len(json.dumps(sample, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        assert encoded_json_bytes(sample) == expected

    # 原始字符串长度 17 KiB（< 32 KiB），但 JSON 转义后约 34 KiB（>= 32 KiB），必须触发 max_bytes 熔断。
    mocker.patch.object(handler, "SPAN_BATCH_MAX_BYTES", 32 * 1024)
    escaped_row = make_flat_span("trace-escaped", "span-escaped", extra={"resource.custom.text": "\n" * (17 * 1024)})
    mocker.patch(
        "apm.core.discover.base.api.unify_query.query_raw",
        side_effect=[
            make_scroll_response([escaped_row], scroll_id="scroll-esc"),
            make_scroll_response([], scroll_id="scroll-esc"),
        ],
    )
    stats = SpanFetchStats()

    spans = handler.list_span_by_trace_ids(["trace-escaped"], window_end_us=WINDOW_END_US, stats=stats)

    assert spans == []
    assert stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=1)


def test_round_deadline_stops_isolation_queue_and_enters_fallback(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    dt_clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    dt_clock.now.return_value = real_datetime.fromtimestamp(10_000)
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed

    redis_client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=redis_client)
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[])
    span_query_cls = mocker.patch("apm.core.discover.base.SpanQuery")
    span_query_cls.QUERY_MAX_LIMIT = 10000
    span_query_cls.return_value.query_group_list.return_value = []
    mocker.patch("apm.core.discover.base.TopoNode.touch_heartbeat", return_value=True)
    mocker.patch("apm.core.discover.base.ThreadPool").return_value.map_ignore_exception.side_effect = lambda fn, args: [
        fn(*item) for item in args
    ]

    page_tids = [f"trace-{i:03d}" for i in range(100)]
    scroll_requests = 0

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, scroll_requests
        if kwargs.get("is_search_after"):
            if "result_table_options" not in kwargs:
                return make_enum_response(page_tids, search_after=[page_tids[-1]])
            return make_enum_response([], include_options=True)

        scroll_requests += 1
        elapsed += 31.0
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        rows = [make_flat_span(tid, f"{tid}-s1") for tid in trace_ids]
        return make_scroll_response(rows, scroll_id="scroll-slow")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    # 整轮 600s 预算应在 ~20 次 31s 请求后停止隔离二分，不能演变成上百次请求。
    assert scroll_requests <= 20
    assert elapsed <= 620.0
    span_query_cls.return_value.query_group_list.assert_called_once()
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "partial_batches=1" in summary
    assert "skipped_trace_ids=100" in summary
    assert "budget_exhausted=True" in summary


def test_discover_enumeration_error_propagates_without_fallback_or_heartbeat(handler: TopoHandler, mocker) -> None:
    dt_clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    dt_clock.now.return_value = real_datetime.fromtimestamp(10_000)
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=redis_client)
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[])
    span_query_cls = mocker.patch("apm.core.discover.base.SpanQuery")
    heartbeat = mocker.patch("apm.core.discover.base.TopoNode.touch_heartbeat")
    mocker.patch(
        "apm.core.discover.base.api.unify_query.query_raw",
        return_value=make_enum_response([], status={"code": "ERR", "message": "enum failed"}),
    )

    with pytest.raises(RuntimeError, match="error status"):
        handler.discover()

    span_query_cls.return_value.query_group_list.assert_not_called()
    heartbeat.assert_not_called()


def test_circuit_breaker_uniform_overflow_halves_batch_and_recovers_all(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_SPANS", 12)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_SPANS", 2000)
    mocker.patch.object(handler, "HEAVY_TRACE_MIN_RATIO", 0.25)

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        trace_ids = next(
            cond["value"]
            for cond in kwargs["query_list"][0]["conditions"]["field_list"]
            if cond["field_name"] == "trace_id"
        )
        if "result_table_options" in kwargs:
            return make_scroll_response([], scroll_id="scroll-half")
        rows = [make_flat_span(tid, f"{tid}-{i}") for tid in trace_ids for i in range(2)]
        return make_scroll_response(rows, scroll_id="scroll-half")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    stats = SpanFetchStats()
    trace_ids = [f"trace-{i}" for i in range(6)]

    spans = handler.list_span_by_trace_ids(trace_ids, window_end_us=WINDOW_END_US, stats=stats)

    assert len(spans) == 12
    assert {span["trace_id"] for span in spans} == set(trace_ids)
    assert stats == SpanFetchStats(requests=5, partial_batches=0, skipped_trace_ids=0)


def test_circuit_breaker_single_trace_overflow_marks_partial_and_skips(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_DURATION_SECONDS", 60.0)
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += 61.0
        return make_scroll_response([make_flat_span("trace-only", "s-1")], scroll_id="scroll-slow")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    stats = SpanFetchStats()

    spans = handler.list_span_by_trace_ids(["trace-only"], window_end_us=WINDOW_END_US, stats=stats)

    assert spans == []
    assert stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=1)


def test_discover_continues_next_page_after_partial_batch_failure(handler: TopoHandler, mocker) -> None:
    clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    clock.now.return_value = real_datetime.fromtimestamp(10_000)
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=redis_client)
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[])
    span_query_cls = mocker.patch("apm.core.discover.base.SpanQuery")
    span_query_cls.QUERY_MAX_LIMIT = 10000
    span_query_cls.return_value.query_group_list.return_value = []
    mocker.patch("apm.core.discover.base.TopoNode.touch_heartbeat", return_value=True)
    mocker.patch("apm.core.discover.base.ThreadPool").return_value.map_ignore_exception.side_effect = lambda fn, args: [
        fn(*item) for item in args
    ]

    mocker.patch.object(handler, "list_trace_ids", return_value=[["trace-bad"], ["trace-ok"]])
    dispatched_batches: list[list[dict[str, Any]]] = []

    def fake_discover_spans(spans: list[dict[str, Any]], template: Any, is_fallback: bool = False) -> bool:
        if not is_fallback:
            dispatched_batches.append(spans)
        return True

    mocker.patch.object(handler, "_discover_spans", side_effect=fake_discover_spans)
    mocker.patch(
        "apm.core.discover.base.api.unify_query.query_raw",
        side_effect=[
            RuntimeError("uq timeout on page 1"),
            make_scroll_response([make_flat_span("trace-ok", "span-ok")], scroll_id="scroll-ok"),
            make_scroll_response([], scroll_id="scroll-ok"),
        ],
    )

    assert handler.discover() is False
    assert len(dispatched_batches) == 1
    assert [span["span_id"] for span in dispatched_batches[0]] == ["span-ok"]
    span_query_cls.return_value.query_group_list.assert_called_once()


def test_discover_returns_false_when_enumeration_budget_exhausted_and_keeps_fallback_checkpoint(
    handler: TopoHandler, mocker, caplog: pytest.LogCaptureFixture
) -> None:
    dt_clock = mocker.patch("apm.core.discover.base.datetime.datetime")
    dt_clock.now.return_value = real_datetime.fromtimestamp(10_000)
    elapsed = 0.0
    mono_clock = mocker.patch("apm.core.discover.base.time")
    mono_clock.monotonic.side_effect = lambda: elapsed

    redis_client = fakeredis.FakeRedis(decode_responses=True)
    mocker.patch.object(ApmCacheHandler, "get_redis_client", return_value=redis_client)
    mocker.patch("apm.core.discover.base.DiscoverContainer.list_discovers", return_value=[])
    span_query_cls = mocker.patch("apm.core.discover.base.SpanQuery")
    span_query_cls.QUERY_MAX_LIMIT = 10000
    span_query_cls.return_value.query_group_list.return_value = []
    mocker.patch("apm.core.discover.base.TopoNode.touch_heartbeat", return_value=True)
    mocker.patch("apm.core.discover.base.ThreadPool").return_value.map_ignore_exception.side_effect = lambda fn, args: [
        fn(*item) for item in args
    ]

    enum_call = 0

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed, enum_call
        if kwargs.get("is_search_after"):
            enum_call += 1
            if enum_call == 1:
                return make_enum_response(["trace-a"], search_after=["trace-a"])
            # 第 2 页枚举耗时 20 s 后跨过 600 s 截止线，返回含 trace-b 的非空页被丢弃。
            elapsed += 20.0
            return make_enum_response(["trace-b"], search_after=["trace-b"])

        if "result_table_options" in kwargs:
            elapsed = 590.0
            return make_scroll_response([], scroll_id="scroll-a")
        return make_scroll_response([make_flat_span("trace-a", "span-a")], scroll_id="scroll-a")

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    cache = ApmCacheHandler()
    check_key = cache.get_cache_key(ApmCacheType.TRACE_DISCOVERY_CHECK, handler.bk_biz_id, handler.app_name)

    with caplog.at_level(logging.INFO, logger="apm"):
        assert handler.discover() is False

    # 兜底检查点仍按原契约推进，任务返回 False（status=partial）且日志标记 budget_exhausted=True。
    assert redis_client.get(check_key) == "10000"
    (summary,) = [record.getMessage() for record in caplog.records if "event=summary" in record.getMessage()]
    assert "budget_exhausted=True" in summary


def test_list_trace_ids_checks_round_deadline_before_first_request(handler: TopoHandler, mocker) -> None:
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.return_value = 601.0
    query_raw = mocker.patch("apm.core.discover.base.api.unify_query.query_raw")
    stats = TracePageStats()

    pages = list(handler.list_trace_ids(stats, window_end_us=WINDOW_END_US, round_deadline=600.0))

    assert pages == []
    query_raw.assert_not_called()
    assert stats == TracePageStats(requests=0, query_duration_s=0.0, budget_exhausted=True)


def test_scroll_span_batch_checks_batch_deadline_before_continuation_request(handler: TopoHandler, mocker) -> None:
    mocker.patch.object(handler, "SPAN_BATCH_MAX_DURATION_SECONDS", 60.0)
    elapsed = 0.0
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed

    def query_raw(**kwargs: Any) -> dict[str, Any]:
        nonlocal elapsed
        elapsed += 31.0
        if "result_table_options" in kwargs:
            return make_scroll_response([], scroll_id="scroll-slow-restore")
        return make_scroll_response([make_flat_span("trace-only", "s-1")], scroll_id="scroll-slow-restore")

    original_restore = handler._compile_raw_query

    def slow_restore_compile(query_builder: Any) -> tuple[Any, list[dict[str, Any]]]:
        data_source, query_list = original_restore(query_builder)
        raw_process = data_source.process_unify_query_log

        def slow_process(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
            nonlocal elapsed
            elapsed += 31.0
            return raw_process(records)

        data_source.process_unify_query_log = slow_process
        return data_source, query_list

    mocker.patch("apm.core.discover.base.api.unify_query.query_raw", side_effect=query_raw)
    mocker.patch.object(handler, "_compile_raw_query", side_effect=slow_restore_compile)
    stats = SpanFetchStats()

    # 第 1 页请求 31 s + 字段还原 31 s = 62 s >= 60 s，必须在发起第 2 页前熔断，不发出空尾页请求。
    spans = handler.list_span_by_trace_ids(["trace-only"], window_end_us=WINDOW_END_US, stats=stats)

    assert spans == []
    assert stats == SpanFetchStats(requests=1, partial_batches=1, skipped_trace_ids=1)


@pytest.mark.parametrize(
    "initial_time,compile_seconds,round_deadline,expected_reason",
    [(599.0, 2.0, 600.0, "round_budget"), (0.0, 61.0, None, "max_duration")],
)
def test_scroll_span_batch_checks_deadlines_before_first_request(
    handler: TopoHandler,
    mocker,
    initial_time: float,
    compile_seconds: float,
    round_deadline: float | None,
    expected_reason: str,
) -> None:
    elapsed: float = initial_time
    clock = mocker.patch("apm.core.discover.base.time")
    clock.monotonic.side_effect = lambda: elapsed
    original_compile = handler._compile_raw_query

    def slow_compile(query_builder: Any) -> tuple[Any, list[dict[str, Any]]]:
        nonlocal elapsed
        result = original_compile(query_builder)
        elapsed += compile_seconds
        return result

    mocker.patch.object(handler, "_compile_raw_query", side_effect=slow_compile)
    query_raw = mocker.patch("apm.core.discover.base.api.unify_query.query_raw")
    stats = SpanFetchStats()

    result = handler._scroll_span_batch(
        ["trace-a"],
        retention_start_us=WINDOW_END_US - 86_400_000_000,
        window_end_us=WINDOW_END_US,
        keep_columns=["trace_id", "span_id"],
        stats=stats,
        round_deadline=round_deadline,
    )

    query_raw.assert_not_called()
    assert stats.requests == 0
    assert result.trip_reason == expected_reason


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

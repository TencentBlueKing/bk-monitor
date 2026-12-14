from copy import deepcopy
import json

import pytest

from ai_agent.services.trace_summary import annotate_trace_result, compact_trace_result


def test_search_spans_only_counts_returned_samples_and_does_not_infer_errors_from_apdex():
    rows = [
        {"status.code": 1, "elapsed_time": 700, "attributes.apdex_type": "frustrated"},
        {"status.code": "1"},
        {"status": {"code": 2}},
        {"status.code": "2"},
        {"status.code": 0},
        {"status": {"code": "0"}},
        {"status.code": 9},
        {},
    ]
    data = {"data": rows, "total": 0}
    original = deepcopy(data)
    result = annotate_trace_result("search_spans", data)
    assert data == original and result["data"] == rows
    summary = result["trace_summary"]
    assert summary["span_count"] == 8
    assert summary["error_count"] == summary["ok_count"] == 2
    assert summary["unset_count"] == summary["unknown_count"] == 2
    assert "样本" in summary["scope"] and "1 正常" in summary["status_hint"]
    assert "slowest_children" not in summary


@pytest.mark.parametrize("code,expected", [("1", "OK"), (0, "UNSET"), (2, "ERROR")])
def test_span_detail_labels_are_explicit_after_compaction(code, expected):
    data = {"span_id": "leaf", "status": {"code": code}, "attributes": {"other": "ignored"}}
    result = {"tool_name": "get_span_detail", "data": annotate_trace_result("get_span_detail", data)}
    view = compact_trace_result(result, lambda _: True)
    summary = view["data"]["trace_summary"]
    assert summary["span"] == {"spanId": "leaf", "status_code": int(code), "status_name": expected}
    assert "单个" in summary["scope"]


@pytest.mark.parametrize("bad_code", [True, False, 1.0, "01", "error", {}, None])
def test_unknown_or_conflicting_status_does_not_become_success_or_error(bad_code):
    data = {"data": [{"status.code": bad_code}, {"status.code": 1, "status": {"code": "2"}}]}
    summary = annotate_trace_result("search_spans", data)["trace_summary"]
    assert summary["unknown_count"] == 2
    assert not summary["error_count"] and not summary["ok_count"]


def test_trace_detail_keeps_root_semantics_and_does_not_classify_a_slow_child_as_an_error():
    spans = [
        {"span_id": "a", "parent_span_id": "", "status": {"code": 0}},
        {"span_id": "b", "parent_span_id": "a", "elapsed_time": 200, "status": {"code": 1}},
        {"span_id": "c", "parent_span_id": "a", "elapsed_time": 1, "status.code": "2"},
        {"span_id": "d", "parent_span_id": "missing", "elapsed_time": 400},
    ]
    summary = annotate_trace_result("get_trace_detail", {"trace_data": spans}, app_name="demo")["trace_summary"]
    assert summary["app_name"] == "demo"
    assert [row["spanId"] for row in summary["root_samples"]] == ["a"]
    assert [row["spanId"] for row in summary["error_samples"]] == ["c"]
    assert [row["status_name"] for row in summary["slowest_children"]] == ["OK", "ERROR"]
    assert summary["unknown_count"] == 1


def test_large_search_keeps_counts_for_all_returned_rows_without_exposing_attributes():
    rows = [
        {"status.code": 1, "resource.service.name": "demo", "span_name": "a" * 250, "attributes": {"extra": "hidden"}}
        for _ in range(10)
    ]
    rows[-1] = {"span_id": "leaf", "parent_span_id": "outer", "status.code": 2}
    payload = {"tool_name": "search_spans", "data": annotate_trace_result("search_spans", {"data": rows})}
    view = compact_trace_result(payload, lambda _: True)
    assert view["truncated"] and "hidden" not in json.dumps(view)
    summary = view["data"]["trace_summary"]
    assert summary["span_count"] == 10 and summary["error_count"] == 1
    assert len(summary["samples"]) == 8
    assert summary["samples"][0]["serviceName"] == "demo"
    assert len(summary["samples"][0]["spanName"]) == 160
    assert summary["error_samples"][0]["spanId"] == "leaf"
    assert summary["error_samples"][0]["parentSpanId"] == "outer"
    smaller = compact_trace_result(view, lambda item: len(json.dumps(item, ensure_ascii=False)) <= 800)
    assert smaller["data"]["trace_summary"]["error_count"] == 1
    assert len(smaller["data"]["trace_summary"]["samples"]) == 1
    assert len(view["data"]["trace_summary"]["samples"]) == 8
    assert compact_trace_result(payload, lambda _: False) is None


def test_unrecognized_or_failed_responses_are_not_interpreted_as_spans():
    for tool, data in [
        ("get_span_detail", {}),
        ("get_span_detail", {"status": "error", "error": "unavailable"}),
        ("get_trace_detail", {"trace_data": []}),
        ("search_spans", {"data": "invalid"}),
        ("other", {"data": [{"status.code": 2}]}),
    ]:
        assert annotate_trace_result(tool, data) is data

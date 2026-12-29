"""日志明细卡使用全量时间桶，检索条件只取自本轮查询。"""

import asyncio
import json
from unittest.mock import Mock

import pytest

from ai_agent.services import observability_tools as obs
from ai_agent.services.alert_diagnosis_cards import extract_observability_from_evidence
from ai_agent.services.component_tools import build_component_tools
from ai_agent.services.generative_ui import CONTRACT_VERSION, TurnPublicationCollector
from ai_agent.services.tool_presentation import build_generative_ui_tools
from ai_agent.tests.test_generative_ui import _install_fake_hermes
from ai_agent.tests.test_inline_observability_tools import _fake_request

_WINDOW = {"start_utc": "2024-01-01T00:00:00+00:00", "end_utc": "2024-01-01T00:03:00+00:00"}
_START = 1704067200000
_FILTERS = {
    "field_list": [
        {"field_name": "level", "op": "eq", "value": ["WARN", "ERROR"]},
        {"field_name": "zone", "op": "ne", "value": ["west"]},
    ],
    "condition_list": ["or"],
}


def _entry(**args):
    return {
        "tool_name": "search_logs",
        "ref_id": "example",
        "arguments": args,
        "data": {"total": 17, "list": [{"log": "example"}]},
    }


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({}, "全部日志"),
        ({"query_string": "*"}, "全部日志"),
        ({"query_string": "status:failed"}, "status:failed"),
        ({"query_string": "*", "conditions": _FILTERS}, 'level IN ("WARN", "ERROR") OR zone != "west"'),
        (
            {"query_string": "a OR b", "conditions": _FILTERS},
            '(a OR b) AND (level IN ("WARN", "ERROR") OR zone != "west")',
        ),
    ],
)
def test_pattern_describes_actual_filters(args, expected):
    data, _ = extract_observability_from_evidence("log_records", _entry(**args))
    assert data["result"]["pattern"] == [{"text": expected}]


def test_real_pattern_and_highlights_take_precedence():
    entry = _entry(query_string="status:failed")
    pattern = [{"text": "task "}, {"text": "*", "highlight": "wildcard"}]
    entry["data"]["pattern"] = pattern
    data, _ = extract_observability_from_evidence("log_records", entry)
    assert data["result"]["pattern"] == pattern


@pytest.fixture
def log_card(monkeypatch, settings):
    _install_fake_hermes(monkeypatch)
    user = obs.capture_user_context(request=_fake_request())
    monkeypatch.setattr(obs, "capture_user_context", lambda **kwargs: user)
    settings.BKLOGSEARCH_HOST = "https://logs.example.test"
    collector = TurnPublicationCollector(
        session_code="example", username=user.username, tenant_id=user.tenant_id, bk_biz_id=7
    )

    def publish(*, generic=False, data=None, args=None, scope=None, window=_WINDOW):
        ref = collector.evidence_store.record(
            "search_logs",
            data if data is not None else _entry()["data"],
            arguments=args or {},
            resource_scope=scope or {"target_type": "index_set", "index_set_id": 3},
            time_window=window,
        )
        if generic:
            tools = {t.name: t.handler for t in build_component_tools(collector)}
            result = tools["publish_component"](component="alert.log_records", version=CONTRACT_VERSION, result_ref=ref)
        else:
            tools = {t.name: t.handler for t in build_generative_ui_tools(collector)}
            result = tools["publish_log_records_card"](result_ref=ref, pattern="ignored", series=[{"key": "ignored"}])
        receipt = json.loads(asyncio.run(result))
        assert receipt["status"] == "staged"
        spec = json.loads(collector.fences[-1].split("\n", 1)[1].rsplit("\n", 1)[0])
        card = spec["elements"]["card"]["props"]["data"]["result"]
        assert receipt["match_count"] == card["matchCount"]
        return card

    return publish


@pytest.mark.parametrize("generic", [False, True])
def test_log_card_uses_full_query_not_sample_page(monkeypatch, log_card, generic):
    from ai_agent.services import log_records

    buckets = [[_START + 120000, 12], [_START, 5], [_START + 60000, 0], [_START + 180000, 0]]
    histogram = Mock(return_value={"series": [{"values": buckets}]})
    monkeypatch.setattr(log_records, "_read_histogram", histogram)
    args = {"query_string": "failed", "conditions": _FILTERS, "offset": 10, "limit": 1, "keep_columns": ["log"]}
    card = log_card(args=args, generic=generic)
    assert card["matchCount"] == 17 and len(card["samples"]) == 1
    assert "failed" in str(card["pattern"]) and "ignored" not in str(card)
    assert card["series"] == [{"key": "logs", "datapoints": [[5, _START], [0, _START + 60000], [12, _START + 120000]]}]
    histogram.assert_called_once()
    user, biz_id, index, query, filters, start, end, step = histogram.call_args.args
    assert user.username == "alice" and (biz_id, index) == (7, 3)
    assert (query, filters, start, end, step) == ("failed", _FILTERS, _START, _START + 180000, "1m")


def test_histogram_keeps_hits_at_inclusive_end(monkeypatch, log_card):
    end = _START + 180000
    buckets = [[end, 2], [_START, 15]]
    monkeypatch.setattr(
        "ai_agent.services.log_records._read_histogram", Mock(return_value={"series": [{"values": buckets}]})
    )
    card = log_card()
    assert card["series"][0]["datapoints"] == [[15, _START], [2, end]]
    assert card["matchCount"] == 17


@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize(("first", "at_end"), [(6000, 0), (12_000, 0), (6000, 3)])
def test_histogram_resolves_raw_hit_limit(monkeypatch, log_card, generic, first, at_end):
    buckets = [[_START, first], [_START + 60000, 3000], [_START + 120000, 1000], [_START + 180000, at_end]]
    histogram = Mock(return_value={"series": [{"values": buckets}], "is_partial": False})
    monkeypatch.setattr("ai_agent.services.log_records._read_histogram", histogram)
    data = {**_entry()["data"], "total": 10_000, "done": False}
    card = log_card(data=data, generic=generic)
    assert card["matchCount"] == first + 4000 + at_end
    assert card["series"][0]["datapoints"] == [[n, t] for t, n in buckets if n]
    assert data["total"] == 10_000 and len(card["samples"]) == 1
    histogram.assert_called_once()


@pytest.mark.parametrize(
    ("detail", "count", "flags"),
    [
        ({"total": 10_000, "total_exact": True}, 10_001, {}),
        ({"total": 10_000, "matchCount": 10_000}, 10_001, {}),
        ({"total": 10_000, "match_count": 10_000}, 10_001, {}),
        ({"total": 10_000}, 9999, {}),
        ({"total": 10_000}, 10_001, {"is_partial": True}),
        ({"total": 10_000}, 10_001, {"truncated": True}),
        ({"total": 10_001}, 10_002, {}),
        ({"total": 17}, 18, {}),
    ],
)
def test_unverified_histogram_never_changes_total(monkeypatch, log_card, detail, count, flags):
    response = {"series": [{"values": [[_START, count]]}], **flags}
    monkeypatch.setattr("ai_agent.services.log_records._read_histogram", Mock(return_value=response))
    card = log_card(data={**_entry()["data"], **detail})
    assert card["series"] == [] and card["matchCount"] == detail["total"]
    assert len(card["samples"]) == 1


@pytest.mark.parametrize("generic", [True, False])
def test_sensitive_query_is_not_in_pattern_or_link(log_card, generic):
    card = log_card(args={"query_string": 'password:"synthetic phrase"'}, window=None, generic=generic)
    assert "synthetic" not in str(card) and "检索条件已隐藏" in str(card["pattern"])
    filters = {"field_list": [{"field_name": "headers.token", "op": "eq", "value": ["synthetic"]}]}
    card = log_card(args={"conditions": filters}, window=None, generic=generic)
    assert "synthetic" not in str(card) and "已隐藏" in str(card["pattern"])


@pytest.mark.parametrize(
    "response",
    [
        None,
        {"is_partial": True, "series": [{"values": [[_START, 17]]}]},
        {"series": [{"values": [[_START, 1]]}]},
        {"series": [{"values": [[_START, 16], [_START, 1]]}]},
        {"series": [{"values": [[_START + 180001, 17]]}]},
        {"series": [{"values": [[_START, -1], [_START + 60000, 18]]}]},
        {"series": [{"values": [[None]]}]},
        RuntimeError("unavailable"),
    ],
)
def test_failed_or_inconsistent_histogram_does_not_replace_details(monkeypatch, log_card, response):
    from ai_agent.services import log_records

    read = Mock(side_effect=[response])
    monkeypatch.setattr(log_records, "_read_histogram", read)
    card = log_card()
    read.assert_called_once()
    assert card["series"] == [] and card["matchCount"] == 17 and "example" in str(card["samples"])


def test_timeout_and_existing_series(monkeypatch, log_card):
    from ai_agent.services import hermes_executor

    read = Mock(return_value=(True, None))
    monkeypatch.setattr(hermes_executor, "run_sync_with_timeout", read)
    assert log_card()["series"] == []
    assert read.call_args.kwargs["timeout"] <= 3
    series = [{"key": "original", "datapoints": [[17, _START]]}]
    assert log_card(data={**_entry()["data"], "series": series})["series"] == series
    read.assert_called_once()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"window": None},
        {"args": {"index_set_id": 4}},
        {"scope": {"target_type": "scene", "index_set_ids": [9]}, "args": {"index_set_id": 3}},
        {"data": {"total": 0, "list": []}},
        {"data": {**_entry()["data"], "is_partial": True}},
    ],
)
def test_no_histogram_outside_verified_scope(monkeypatch, log_card, kwargs):
    from ai_agent.services import log_records

    read = Mock()
    monkeypatch.setattr(log_records, "_read_histogram", read)
    assert log_card(**kwargs)["series"] == []
    read.assert_not_called()


def test_scene_counts_only_a_complete_unpaginated_result(monkeypatch, log_card):
    from ai_agent.services import log_records

    read = Mock()
    monkeypatch.setattr(log_records, "_read_histogram", read)
    scope = {"target_type": "scene", "index_set_ids": [3, 6]}
    rows = [{"log": "sample", "dtEventTimeStamp": _START + offset} for offset in (0, 1, 60000, 180000)]
    data = {"list": rows, "total": 4}
    card = log_card(scope=scope, args={"target_type": "scene"}, data=data)
    assert card["series"][0]["datapoints"] == [[2, _START], [1, _START + 60000], [1, _START + 180000]]
    assert log_card(scope=scope, data={**data, "total": 5})["series"] == []
    assert log_card(scope=scope, data={**data, "done": False})["series"] == []
    rows[-1]["dtEventTimeStamp"] += 1
    assert log_card(scope=scope, data=data)["series"] == []
    read.assert_not_called()

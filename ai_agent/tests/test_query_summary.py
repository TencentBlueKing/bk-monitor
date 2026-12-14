"""合成策略和面板，验证两层预算下都能保留可解释的证据。"""

from copy import deepcopy
import json

import pytest

from ai_agent.services import observability_tools as obs
from ai_agent.services.query_summary import compact_query_result
from ai_agent.services.tool_presentation import bound_tool_result_for_model


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(obs, "MAX_RESPONSE_BYTES", 1600)
    return obs.InlineObservabilitySession.__new__(obs.InlineObservabilitySession)


def _views(session, payload):
    original = deepcopy(payload)
    hosted = session._apply_row_keyword_and_cap(payload, None)
    assert obs._json_size(hosted) <= obs.MAX_RESPONSE_BYTES
    for source in (hosted, payload):
        result = bound_tool_result_for_model(source, limit=900, result_ref="ev-2")
        assert result["result_ref"] == "ev-2" and result["truncated"]
        assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) <= 900
        yield result
    assert original == payload


def _strategy():
    return {
        "id": 5,
        "name": "sample",
        "is_enabled": True,
        "items": [{"target": ["x" * 3200], "algorithms": [{"config": [7]}], "query_configs": [{"agg_interval": 5}]}],
        "detects": [{"level": 1, "trigger_config": {"count": 2}}],
        "notice": {"signal": ["abnormal"], "config": {"interval": 12, "template": "y" * 1800}},
    }


@pytest.mark.parametrize("detail", [True, False])
def test_strategy_preserves_trigger_period_and_notice(session, detail):
    row = _strategy()
    payload = {"tool_name": "get_alarm_strategy", "data": row}
    if not detail:
        payload = {
            "tool_name": "search_alarm_strategies",
            "data": {"strategy_config_list": [row], "user_group_list": ["z" * 8000], "total": 6},
        }
    for result in _views(session, payload):
        data = result["data"]
        if not detail:
            assert data["total"] == 6 and result["returned"] == 1
            data = data["strategy_config_list"][0]
        assert data["is_enabled"] is True
        assert data["items"] == [{"algorithms": [{"config": [7]}], "query_configs": [{"agg_interval": 5}]}]
        assert data["detects"] == row["detects"]
        assert data["notice"] == {"signal": ["abnormal"], "config": {"interval": 12}}


def test_keyword_filters_strategy_rows_instead_of_the_largest_sidebar(session):
    payload = {
        "tool_name": "search_alarm_strategies",
        "data": {
            "strategy_config_list": [{"name": "one"}, {"name": "two"}],
            "strategy_label_list": ["one" * 1000],
            "total": 5,
        },
    }
    result = session._apply_row_keyword_and_cap(payload, "two")
    assert result["data"] == {"strategy_config_list": [{"name": "two"}], "total": 5}
    assert result["host_filter"]["matched_rows"] == 1 and result["host_filter"]["upstream_rows"] == 2


def test_dashboard_summary_preserves_nested_queries_and_variables_at_both_limits(session):
    panel = {"title": "Sample", "targets": [{"expr": "sum(metric)"}]}
    config = {
        "panels": [{"targets": [{"expr": "x" * 1050}]}, {"type": "row", "panels": [panel]}],
        "templating": {"list": [{"name": "key", "type": "query", "options": ["x" * 4000]}]},
    }
    payload = {"tool_name": "get_dashboard_detail_by_uid", "data": {"title": "Test", "data": json.dumps(config)}}
    for view in _views(session, payload):
        assert view["data"]["panels"] == [panel]
        assert view["data"]["variables"] == [{"name": "key", "type": "query"}]
        assert (view["original_count"], view["returned"]) == (2, 1)


def test_no_projection_for_errors_invalid_configs_or_small_results():
    payload = {"tool_name": "get_dashboard_detail_by_uid", "data": {"data": "not-json"}}
    assert compact_query_result(payload, lambda _: True) is None
    payload = {"tool_name": "get_alarm_strategy", "data": {"id": 4, "other": "keep"}}
    assert bound_tool_result_for_model(payload) == payload
    for extra in ({"isError": True}, {"status": "partial_result"}):
        assert compact_query_result({**payload, **extra}, lambda _: True) is None

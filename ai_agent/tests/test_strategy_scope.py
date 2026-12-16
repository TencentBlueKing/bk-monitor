"""策略筛选、上游分页和两层预算分别说明，不能把已展示条数当作总数。"""

from copy import deepcopy

import pytest

from ai_agent.services import observability_tools as obs
from ai_agent.services.query_summary import enrich_strategy_result
from ai_agent.services.tool_presentation import bound_tool_result_for_model


def _result(*ids, total=12):
    return {
        "tool_name": "search_alarm_strategies",
        "status": "success",
        "data": {
            "total": total,
            "strategy_config_list": [
                {
                    "id": i,
                    "is_enabled": True,
                    "items": [{"query_configs": [{"metric_id": "sample.value"}]}],
                    "detects": [{"trigger_config": {"count": 2}}],
                    "notice": {"signal": ["abnormal"]},
                }
                for i in ids
            ],
        },
    }


def test_strategy_page_before_local_filter_is_not_a_metric_total():
    payload = _result(1, 2)
    payload["data"]["strategy_config_list"][0]["name"] = "example"
    values = {"conditions": [{"key": "query", "value": ["example"]}], "page": 2, "page_size": 2}
    original = deepcopy(payload)
    enriched = enrich_strategy_result(payload, values)
    session = obs.InlineObservabilitySession.__new__(obs.InlineObservabilitySession)
    result = session._apply_row_keyword_and_cap(enriched, "example")
    assert payload == original
    scope = result["strategy_scope"]
    assert scope["filter_keys"] == ["query"] and "候选" in scope["total_scope"]
    assert (scope["page"], scope["page_size"], scope["page_rows"], scope["next_page"]) == (2, 2, 2, 3)
    assert result["host_filter"]["matched_rows"] == 1 and result["data"]["total"] == 12


def test_whole_page_survives_large_sidebar_then_model_budget_reduces_rows(monkeypatch):
    payload = _result(*range(12))
    payload["data"]["strategy_label_list"] = ["x" * 6000]
    values = {
        "conditions": [{"key": "metric_id", "value": ["sample.value"]}, {"key": "strategy_status", "value": ["ON"]}],
        "page_size": 12,
    }
    enriched = enrich_strategy_result(payload, values)
    session = obs.InlineObservabilitySession.__new__(obs.InlineObservabilitySession)
    monkeypatch.setattr(obs, "MAX_RESPONSE_BYTES", 4000)
    hosted = session._apply_row_keyword_and_cap(enriched, None)
    scope = hosted["strategy_scope"]
    assert scope["filter_keys"] == ["metric_id", "strategy_status"] and "指定 metric_id" in scope["total_scope"]
    assert scope["next_page"] is None
    assert hosted["truncated"] and not hosted["rows_truncated"]
    assert hosted["returned"] == hosted["original_count"] == 12
    assert hosted["data"]["strategy_config_list"] == payload["data"]["strategy_config_list"]

    model = bound_tool_result_for_model(hosted, limit=1200, result_ref="ev-1")
    assert model["strategy_scope"] == scope and model["rows_truncated"]
    assert 0 < model["returned"] < model["original_count"] == 12
    assert "减小 page_size" in model["truncation_hint"]
    assert model["result_ref"] == "ev-1" and model["data"]["total"] == 12
    assert model["data"]["strategy_config_list"][0] == payload["data"]["strategy_config_list"][0]
    assert hosted["rows_truncated"] is False


def test_model_keeps_row_loss_from_host_even_when_headings_fit(monkeypatch):
    payload = enrich_strategy_result(_result(1, 2, 3, total=3), {})
    payload["data"]["strategy_config_list"][0]["labels"] = ["x" * 3500]
    session = obs.InlineObservabilitySession.__new__(obs.InlineObservabilitySession)
    monkeypatch.setattr(obs, "MAX_RESPONSE_BYTES", 1400)
    hosted = session._apply_row_keyword_and_cap(payload, None)
    assert hosted["rows_truncated"] and hosted["returned"] == 2
    model = bound_tool_result_for_model(hosted, limit=480)
    assert model["rows_truncated"] and model["original_count"] == 3
    assert model["strategy_scope"]["page_rows"] == 3
    assert 0 < model["returned"] <= 2


@pytest.mark.parametrize("total", [None, False, -1])
def test_invalid_total_is_not_a_last_page(total):
    result = enrich_strategy_result(_result(total=total), {})
    assert "next_page" not in result["strategy_scope"]


def test_strategy_error_or_partial_result_does_not_imply_coverage():
    for extra in ({"status": "partial_result"}, {"isError": True}, {"tool_name": "other"}):
        result = {**_result(1), **extra}
        assert enrich_strategy_result(result, {}) is result


def test_blank_metric_id_is_not_exact_coverage():
    result = enrich_strategy_result(_result(1), {"conditions": [{"key": "metric_id", "value": [" "]}]})
    assert result["strategy_scope"]["filter_keys"] == []
    assert "指定 metric_id" not in result["strategy_scope"]["total_scope"]

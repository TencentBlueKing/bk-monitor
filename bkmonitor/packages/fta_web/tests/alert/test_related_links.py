import json
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from bkmonitor.documents import AlertDocument
from bkmonitor.utils.time_tools import utc2biz_str
from constants.alert import APMTargetType, EventTargetType
from fta_web.alert_v2 import target as target_module
from fta_web.alert_v2.related_links import get_alert_related_links
from fta_web.alert_v2.target import APMServiceTarget


def make_alert(
    metric_field: str = "rpc_server_handled_total", target_type: str = APMTargetType.SERVICE
) -> AlertDocument:
    return AlertDocument(
        id="12345",
        event={"bk_biz_id": 2, "target_type": target_type, "target": "shop:checkout", "time": 1700000600},
        first_anomaly_time=1700000300,
        duration=300,
        extra_info={
            "strategy": {"items": [{"query_configs": [{"metric_field": metric_field}]}]},
            "origin_alarm": {
                "data": {
                    "dimension_fields": ["app_name", "service_name"],
                    "dimensions": {"app_name": "other-app", "service_name": "other-service"},
                },
            },
        },
    )


def test_non_apm_target_skips_log_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    log_lookup = Mock(return_value=[])
    monkeypatch.setattr(APMServiceTarget, "list_related_log_targets", log_lookup)

    assert get_alert_related_links(make_alert(target_type=EventTargetType.HOST)) == []
    log_lookup.assert_not_called()


def test_malformed_apm_target_skips_log_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    alert = make_alert()
    alert.event.target = "missing-service"
    log_lookup = Mock(return_value=[])
    monkeypatch.setattr(APMServiceTarget, "list_related_log_targets", log_lookup)

    assert get_alert_related_links(alert) == []
    log_lookup.assert_not_called()


@pytest.mark.parametrize(
    ("metric_field", "expected_display"),
    [
        ("rpc_server_handled_total", {"apm_trace": False, "apm_rpc": True}),
        ("request_count", {"apm_trace": False}),
    ],
)
def test_apm_links_use_event_target_without_logs(
    monkeypatch: pytest.MonkeyPatch, metric_field: str, expected_display: dict[str, bool]
) -> None:
    monkeypatch.setattr(APMServiceTarget, "list_related_log_targets", lambda _self: [])

    links = get_alert_related_links(make_alert(metric_field))

    assert {link["type"]: link["display"] for link in links} == expected_display
    for link in links:
        assert link["text"]
        params = parse_qs(urlsplit(link["url"]).fragment.partition("?")[2])
        if link["type"] == "apm_rpc":
            assert params["filter-app_name"] == ["shop"]
            assert params["filter-service_name"] == ["checkout"]
        else:
            assert params["app_name"] == ["shop"]
            assert any(condition["value"] == ["checkout"] for condition in json.loads(params["where"][0]))


def test_log_lookup_error_keeps_apm_links(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        APMServiceTarget, "list_related_log_targets", Mock(side_effect=RuntimeError("log backend down"))
    )

    links = get_alert_related_links(make_alert())

    assert {link["type"] for link in links} == {"apm_rpc", "apm_trace"}


def test_apm_target_without_saved_alarm_data(monkeypatch: pytest.MonkeyPatch) -> None:
    alert = make_alert()
    alert.extra_info = {"strategy": alert.strategy}
    monkeypatch.setattr(APMServiceTarget, "list_related_log_targets", lambda _self: [])

    assert {link["type"] for link in get_alert_related_links(alert)} == {"apm_rpc", "apm_trace"}


def test_log_links_preserve_index_business_and_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    addition = [{"field": "service", "operator": "=", "value": ["a&b"]}]
    keyword = 'message: "error & timeout"'
    targets = [
        {"index_set_id": 100, "index_set_name": "app", "bk_biz_id": 8, "addition": addition},
        {"index_set_id": 200, "index_set_name": "system", "keyword": keyword},
    ]
    monkeypatch.setattr(APMServiceTarget, "list_related_log_targets", lambda _self: targets)

    log_links = [link for link in get_alert_related_links(make_alert()) if link["type"] == "log_search"]

    assert len(log_links) == 2
    assert all(link["display"] is False for link in log_links)
    queries = {}
    for link in log_links:
        path, _, query = urlsplit(link["url"]).fragment.partition("?")
        queries[path] = parse_qs(query)
    assert queries["/retrieve/100"]["bizId"] == ["8"]
    assert json.loads(queries["/retrieve/100"]["addition"][0]) == addition
    assert queries["/retrieve/200"]["bizId"] == ["2"]
    assert queries["/retrieve/200"]["keyword"] == [keyword]


def test_clustering_log_link_uses_signature_and_clustering_window(monkeypatch: pytest.MonkeyPatch) -> None:
    alert = make_alert()
    alert.begin_time = 1700000400
    alert.latest_time = 1700000800
    alert.extra_info = {
        "strategy": {
            "labels": ["LogClustering/Count/42"],
            "items": [{"query_configs": [{"data_source_label": "bk_log_search", "agg_dimension": ["signature"]}]}],
        },
        "origin_alarm": {"data": {"dimension_fields": ["signature"], "dimensions": {"signature": "timeout"}}},
    }
    monkeypatch.setattr(target_module, "get_biz_index_sets_with_cache", lambda **_: [{"index_set_id": 42}])
    monkeypatch.setattr(target_module, "log_relation_list", lambda **_: [])

    [link] = [link for link in get_alert_related_links(alert) if link["type"] == "log_search"]
    path, _, query = urlsplit(link["url"]).fragment.partition("?")
    params = parse_qs(query)
    assert path == "/retrieve/42"
    assert params["search_mode"] == ["ui"]
    assert params["start_time"] == [utc2biz_str(alert.begin_time - 3600)]
    assert params["end_time"] == [utc2biz_str(alert.latest_time)]
    assert json.loads(params["addition"][0]) == [{"field": "signature", "operator": "=", "value": ["timeout"]}]

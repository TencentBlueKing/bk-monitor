import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs

import pytest

from alarm_backends.service.new_report.handler import clustering
from bkmonitor.report.serializers import ScenarioConfigSerializer


@pytest.fixture
def group_report():
    serializer = ScenarioConfigSerializer(
        data={
            "index_set_id": 1,
            "is_show_new_pattern": False,
            "pattern_level": "05",
            "log_display_count": 5,
            "year_on_year_change": "all",
            "year_on_year_hour": 1,
            "generate_attachment": False,
            "log_col_show_type": "log",
            "group_by": ["host"],
        }
    )
    serializer.is_valid(raise_exception=True)
    report = SimpleNamespace(
        id=1, bk_biz_id=1, scenario_config=serializer.validated_data, frequency={}, content_config={"title": "test"}
    )
    with (
        patch.object(clustering, "api", MagicMock()) as api,
        patch.object(clustering, "get_data_range", return_value={"start_time": 0, "end_time": 1}),
        patch.object(clustering, "bk_biz_id_to_space_uid", return_value="test"),
        patch.object(clustering, "SpaceApi"),
    ):
        api.log_search.get_clustering_config.return_value = {"is_group": True}
        api.log_search.search_index_set.return_value = []
        yield clustering.ClusteringReportHandler(report), api.log_search


def pattern(group, change=None, new=False):
    return {
        "signature": "s",
        "pattern": "p",
        "group": [group],
        "is_new_class": new,
        "count": 1,
        "percentage": 25,
        "year_on_year_count": change,
        "year_on_year_percentage": change,
    }


@pytest.mark.parametrize("suffix", ["", "_en"])
def test_group_mail_with_partial_comparison_and_distinct_samples(group_report, suffix):
    handler, search = group_report
    search.search_pattern.return_value = [
        dict(pattern("a", new=True), origin_log="sample-a"),
        dict(pattern("b"), origin_log="sample-b"),
        pattern("c", change=0),
    ]
    params = handler.render(handler.get_render_params())
    assert search.search_pattern.call_args.args[0]["bk_biz_id"] == handler.report.bk_biz_id
    assert search.search_pattern.call_args.args[0]["include_origin_log"] is True
    assert search.search_pattern.call_args.args[0]["group_by"] == params["group_by"] == ["host"]
    route = parse_qs(params["log_search_url"].split("?", 1)[1])["clusterRouteParams"][0]
    assert json.loads(route)["requestData"]["group_by"] == ["host"]
    search.search_index_set_log.assert_not_called()
    assert params["clustering_fields"] == ""
    template = (
        Path(__file__).parents[1] / "templates" / params["mail_template_path"].replace(".jinja", f"{suffix}.jinja")
    )
    html = clustering.Environment().from_string(template.read_text()).render(**params)
    assert html.count("<td>--</td>") == 4
    assert "<td>0%</td>" in html
    for value in ("sample-a", "sample-b", "p"):
        assert f"<td>{value}</td>" in html


@pytest.mark.parametrize("direction", ["rise", "decline"])
def test_unknown_change_excluded_by_direction(group_report, direction):
    handler, search = group_report
    handler.report.scenario_config["year_on_year_change"] = direction
    search.search_pattern.return_value = [pattern("a"), pattern("b", change=0)]
    rows = handler.get_render_params()["all_patterns"]["patterns"]["data"]
    assert [row["group"] for row in rows] == [["b"]]


@pytest.mark.parametrize(("display", "expected"), [("log", "sample"), ("pattern", "")])
def test_group_keeps_counts_and_sends_when_template_missing(group_report, display, expected):
    handler, search = group_report
    handler.report.scenario_config["log_col_show_type"] = display
    search.search_pattern.return_value = [dict(pattern("a"), pattern="", origin_log="sample")]
    params = handler.get_render_params()
    patterns = params["all_patterns"]["patterns"]
    assert patterns["pattern_count"] == patterns["log_count"] == 1
    assert patterns["data"][0]["pattern"] == expected
    assert handler.send_check(params)


def test_empty_group_with_default_display_skips_send(group_report):
    handler, search = group_report
    handler.report.scenario_config.pop("log_col_show_type")
    search.search_pattern.return_value = []
    assert not handler.send_check(handler.get_render_params())
    assert "include_origin_log" not in search.search_pattern.call_args.args[0]


def test_single_index_keeps_original_log_lookup(group_report):
    handler, search = group_report
    search.get_clustering_config.return_value = {"clustering_fields": "message"}
    search.search_pattern.return_value = [dict(pattern("b"), pattern=""), pattern("a")]
    search.search_index_set_log.return_value = {"list": [{"message": "single"}]}
    rows = handler.get_render_params()["all_patterns"]["patterns"]["data"]
    assert len(rows) == 1
    assert rows[0]["pattern"] == "single"
    assert search.search_pattern.call_args.args[0]["bk_biz_id"] == handler.report.bk_biz_id
    assert search.search_index_set_log.call_args.args[0]["bk_biz_id"] == handler.report.bk_biz_id
    assert "include_origin_log" not in search.search_pattern.call_args.args[0]

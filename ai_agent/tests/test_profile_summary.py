from copy import deepcopy

import pytest

from ai_agent.services.profile_summary import compact_profile


def _frame():
    # The same leaf is reached through two different paths.
    return {
        "schema": {
            "fields": [
                {"name": "level"},
                {"name": "value", "config": {"unit": "ns"}},
                {"name": "self", "config": {"unit": "ns"}},
                {"name": "label", "config": {"type": {"enum": {"text": ["root", "branch", "leaf"]}}}},
            ]
        },
        "data": {"values": [[0, 1, 2, 1], [10, 7, 4, 3], [0, 3, 4, 3], [0, 1, 2, 2]]},
    }


def test_hotspots_use_all_self_values_and_decode_labels_before_ranking():
    frame = _frame()
    original = deepcopy(frame)
    result = compact_profile(frame)
    assert frame == original
    assert result["frame_count"] == 4
    assert result["self_total"] == 10
    assert result["unit"] == "ns"
    assert result["hotspots"] == [
        {"label": "leaf", "self": 7, "share_pct": 70.0},
        {"label": "branch", "self": 3, "share_pct": 30.0},
    ]
    frame["schema"]["fields"].reverse()
    frame["data"]["values"].reverse()
    assert compact_profile(frame) == result


def test_limit_only_affects_display_and_keeps_function_suffix():
    frame = _frame()
    fields = frame["schema"]["fields"]
    fields[3]["config"]["type"]["enum"]["text"] = ["root", *map(str, range(8)), "x" * 200 + "leaf"]
    fields[2].pop("config")
    frame["data"]["values"] = [[0] + [1] * 9, [10] + [1] * 8 + [2], [0] + [1] * 8 + [2], list(range(10))]
    result = compact_profile(frame)
    assert result["unit"] is None
    assert result["hotspot_count"] == 9
    assert len(result["hotspots"]) == 8
    first = result["hotspots"][0]
    assert len(first["label"]) <= 120 and first["label"].endswith("leaf")
    assert first["share_pct"] == 20.0


@pytest.mark.parametrize(
    "column, bad_value",
    [(0, 4), (0, 0), (1, float("inf")), (2, -1), (2, True), (2, float("nan")), (3, -1), (3, 3), (3, "1")],
)
def test_bad_frame_at_tail_cannot_produce_partial_ranking(column, bad_value):
    frame = _frame()
    frame["data"]["values"][column][-1] = bad_value
    assert compact_profile(frame) is None


def test_no_summary_for_empty_incomplete_or_unrecognized_graphs():
    frame = _frame()
    for data in (None, {}, {**frame, "status": "error"}, {**frame, "isError": True}, {**frame, "truncated": True}):
        assert compact_profile(data) is None
    frame["data"]["values"][2] = [0] * 4
    assert compact_profile(frame) is None
    frame = _frame()
    frame["data"]["values"][3].pop()
    assert compact_profile(frame) is None
    frame = _frame()
    frame["schema"]["fields"][3].pop("config")
    assert compact_profile(frame) is None


def test_profile_summary_survives_both_limits_without_shortening_time_range(monkeypatch):
    from ai_agent.services import observability_tools as obs
    from ai_agent.services.tool_presentation import bound_tool_result_for_model

    frame = _frame()
    frame["schema"]["fields"][3]["config"]["type"]["enum"]["text"].append("x" * 4096)
    query = {"time_window": {"duration_seconds": 120}}
    raw = {"tool_name": "query_graph_profile", "data": frame, "host_query": query}
    monkeypatch.setattr(obs, "MAX_RESPONSE_BYTES", 1024)
    session = obs.InlineObservabilitySession.__new__(obs.InlineObservabilitySession)
    for source in (raw, session._apply_row_keyword_and_cap(raw, None)):
        result = bound_tool_result_for_model(source, limit=900, result_ref="ev-1")
        assert result["truncated"] and result["host_query"] == query and result["result_ref"] == "ev-1"
        assert result["data"] == {"profile_summary": compact_profile(frame)}
    assert "profile_summary" not in frame


def test_grafana_flame_diagrammer_formats_file_and_frozen_module_labels_with_separators(monkeypatch):
    import json
    from pathlib import Path
    import sys
    import types

    from django.conf import settings

    monkeypatch.setattr(settings, "APM_PROFILING_AGG_METHOD_MAPPING", {}, raising=False)
    diagrams_dir = Path(__file__).resolve().parents[2] / "bkmonitor" / "packages" / "apm_web" / "profile" / "diagrams"
    for pkg_name, pkg_path in (
        ("apm_web", diagrams_dir.parents[1]),
        ("apm_web.profile", diagrams_dir.parent),
        ("apm_web.profile.diagrams", diagrams_dir),
    ):
        if pkg_name not in sys.modules:
            pkg = types.ModuleType(pkg_name)
            pkg.__path__ = [str(pkg_path)]
            monkeypatch.setitem(sys.modules, pkg_name, pkg)

    from apm_web.profile.diagrams.grafana_flame import GrafanaFlameDiagrammer
    from apm_web.profile.diagrams.tree_converter import TreeConverter

    stacktrace = [
        {
            "lines": [
                {
                    "function": {
                        "systemName": "__subclasscheck__",
                        "fileName": "<frozen abc>",
                        "name": "__subclasscheck__",
                    }
                },
                {
                    "function": {
                        "systemName": "__init__",
                        "fileName": "rest_framework/fields.py",
                        "name": "__init__",
                    }
                },
                {
                    "function": {
                        "systemName": "do_syscall_64",
                        "fileName": "",
                        "name": "do_syscall_64",
                    }
                },
            ]
        }
    ]
    converter = TreeConverter()
    converter.convert(
        {
            "list": [
                {
                    "sample_type": "cpu/nanoseconds",
                    "dtEventTimeStamp": 1700000000000,
                    "value": 400,
                    "stacktrace": json.dumps(stacktrace),
                }
            ]
        }
    )
    drawn = GrafanaFlameDiagrammer().draw(converter)
    enum_labels = drawn["frame_data"]["schema"]["fields"][3]["config"]["type"]["enum"]["text"]
    assert enum_labels == [
        "total",
        "do_syscall_64",
        "rest_framework/fields.py:__init__",
        "<frozen abc>:__subclasscheck__",
    ]
    summary = compact_profile(drawn["frame_data"])
    assert summary["hotspots"] == [{"label": "<frozen abc>:__subclasscheck__", "self": 400, "share_pct": 100.0}]

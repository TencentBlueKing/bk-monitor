"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from django.urls import resolve
from elasticsearch_dsl import Search
from elasticsearch_dsl.response import Response
from rest_framework.exceptions import PermissionDenied

from bkmonitor.iam import ActionEnum
from fta_web.assign import history
from fta_web.assign.resources import MatchHistoryV2Resource
from fta_web.assign.views import RuleOperateViewSet

START = 1796601600
END = START + 7 * 86400
PARAMS = {"bk_biz_id": 2, "start_time": START, "end_time": END}


def document(alert_id="179660161000000001", when=START):
    return {
        "id": alert_id,
        "alert_name": "订单请求超时",
        "begin_time": when,
        "create_time": when + 10,
        "event": {"description": "请求耗时超过阈值"},
        "severity": 2,
        "extra_info": {
            "dispatch_evaluation": {
                "status": "matched",
                "evaluated_at": when + 12,
                "notification": {"source": "dispatch", "user_groups": [10], "follow_groups": []},
            },
            "matched_rule_info": {
                "matched_rules": [
                    {
                        "rule_id": 11,
                        "group_id": 7,
                        "group_name": "订单服务",
                        "priority": 100,
                        "action_types": ["notice"],
                        "matched_at": when + 11,
                        "suppressed_actions": {},
                    }
                ],
                "rule_snaps": {
                    "11": {
                        "id": 11,
                        "assign_group_id": 7,
                        "bk_biz_id": 2,
                        "is_enabled": True,
                        "conditions": [{"field": "tags.team", "method": "eq", "value": ["orders"]}],
                        "actions": [{"action_type": "notice", "is_enabled": True}],
                        "user_groups": [10],
                        "alert_severity": 0,
                        "additional_tags": [],
                    }
                },
                "notice_appointees": [10],
                "itsm_actions": {},
                "follow_groups": [],
                "dispatch_result": {"ai_analysis": None, "noise": False},
                "history_complete": True,
            },
        },
    }


@pytest.fixture
def query(monkeypatch, settings):
    settings.ENABLE_MULTI_TENANT_MODE = False
    settings.FTA_ES_RETENTION = 365
    monkeypatch.setattr(history, "time", SimpleNamespace(time=lambda: END + 86400))

    def run(docs, fallback=(), **params):
        requests = []
        results = iter([docs, fallback])

        def execute(search):
            requests.append((search._index, search.to_dict()))
            response = next(results)
            if isinstance(response, list) or isinstance(response, tuple):
                response = {"hits": {"hits": [{"_source": doc} for doc in response]}}
            return Response(search, response)

        monkeypatch.setattr(Search, "execute", execute)
        data = MatchHistoryV2Resource().request({**PARAMS, **params})
        return data, requests

    return run


def test_route_and_both_permissions():
    route = resolve("/rule_operate/match_history_v2/", urlconf="fta_web.assign.urls")
    assert route.func.actions == {"post": "match_history_v2"}
    view = RuleOperateViewSet()
    view.action = "match_history_v2"
    assert [p.actions for p in view.get_permissions()] == [[ActionEnum.VIEW_RULE], [ActionEnum.VIEW_EVENT]]
    view.action = "match_debug_v2"
    assert [p.actions for p in view.get_permissions()] == [[ActionEnum.MANAGE_RULE]]


@pytest.mark.parametrize("denied", [ActionEnum.VIEW_RULE, ActionEnum.VIEW_EVENT])
def test_missing_either_permission_denies_history(monkeypatch, denied):
    def check(request, actions, resources):
        if denied in actions:
            raise PermissionDenied()

    monkeypatch.setattr("bkmonitor.iam.drf._fw_check_any", check)
    monkeypatch.setattr("bkmonitor.iam.drf.is_biz_in_tenant", lambda *args: True)
    view = RuleOperateViewSet()
    view.action = "match_history_v2"
    request = SimpleNamespace(method="POST", biz_id=2, data=PARAMS)
    with pytest.raises(PermissionDenied):
        view.check_permissions(request)


@pytest.mark.parametrize(
    "invalid",
    [
        {"bk_biz_id": 0},
        {"bk_biz_id": -1},
        {"start_time": END},
        {"start_time": END + 1},
        {"end_time": END + 1},
        {"start_time": START * 1000, "end_time": START * 1000 + 10},
        {"max_alert_count": 0},
        {"max_alert_count": 1001},
        {"assign_group_ids": [0]},
    ],
)
def test_invalid_query(invalid):
    assert not MatchHistoryV2Resource.RequestSerializer(data={**PARAMS, **invalid}).is_valid()


def test_query_uses_actual_window_business_and_tenant(query, settings, monkeypatch):
    settings.ENABLE_MULTI_TENANT_MODE = True
    monkeypatch.setattr(history, "get_request_tenant_id", lambda: "tenant")
    data, requests = query([], bk_biz_id=-8)
    assert data["groups"] == [] and data["meta"]["history_complete"]
    for (indices, body), field in zip(requests, ["begin_time", "create_time"], strict=True):
        assert any("20261215" in index for index in indices)
        filters = body["query"]["bool"]["filter"]
        assert {"term": {"event.bk_biz_id": -8}} in filters
        assert {"term": {"bk_tenant_id": "tenant"}} in filters
        assert {"range": {field: {"gte": START, "lt": END}}} in filters
        assert "extra_info" not in body["_source"]
        assert body["size"] == history.SCAN_LIMIT + 1
        assert body["collapse"] == {"field": "id"}
        if field == "create_time":
            assert {"bool": {"must_not": [{"exists": {"field": "begin_time"}}]}} in filters


def test_reindex_dedup_missing_time_and_stable_order(query):
    latest = document("30", START + 5)
    older = {**latest, "alert_name": "旧副本"}
    fallback = document("40", START)
    del fallback["begin_time"]
    data, _ = query([latest, older, document("20", START + 5)], [fallback])
    samples = data["groups"][0]["rules"][0]["alerts"]
    assert [s["id"] for s in samples] == ["40", "30", "20"]
    assert samples[0]["time"] == START + 10 and samples[1]["alert_name"] == latest["alert_name"]
    assert data["meta"]["returned_alert_count"] == data["meta"]["scanned_alert_count"] == 3


def test_historical_group_and_rule_versions_keep_original_conditions(query):
    a, b, c = document("1"), document("2"), document("3")
    b["extra_info"]["matched_rule_info"]["matched_rules"][0].update(group_name="旧组", priority=90)
    snap = c["extra_info"]["matched_rule_info"]["rule_snaps"]["11"]
    configured = [{"field": "dynamic_group", "method": "eq", "value": ["g"]}]
    snap.update(
        configured_conditions=configured,
        conditions=[{"field": "bk_host_id", "value": [123]}],
        last_group_index=2,
        last_upgrade_time=START,
    )
    data, _ = query([a, b, c])
    current, old = data["groups"]
    assert old["group_name"] == "旧组" and old["priority"] == 90
    first, second = current["rules"]
    assert first["id"] == second["id"] == 11 and current["alerts_count"] == 2
    assert first["conditions"] == configured
    assert "last_group_index" not in first and "last_upgrade_time" not in first
    assert second["conditions"][0]["field"] == "tags.team"


def test_directions_partial_suppression_and_attributes_do_not_mutate_snapshot(query):
    doc = document()
    info = doc["extra_info"]["matched_rule_info"]
    row = info["matched_rules"][0]
    row.update(action_types=["ai_analysis"], attributes_selected=True, suppressed_actions={"notice": "noise_won"})
    ai = {"alert_chat_ids": ["alert-team"], "incident_chat_ids": ["incident-team"]}
    info["rule_snaps"]["11"]["actions"].append({"action_type": "ai_analysis", "is_enabled": True, **ai})
    info["dispatch_result"] = {"noise": True, "noise_scopes": ["dispatch"], "ai_analysis": ai}
    info["matched_rules"].append({**row, "rule_id": 12, "action_types": [], "attributes_selected": False})
    info["rule_snaps"]["12"] = {**info["rule_snaps"]["11"], "id": 12}
    before = deepcopy(doc)
    data, _ = query([doc])
    effective, suppressed = data["groups"][0]["rules"]
    assert effective["dispatch_config"]["ai_analysis"] == ai
    assert effective["suppressed_alerts"] == [] and suppressed["alerts"] == []
    assert suppressed["suppressed_alerts"][0]["attributes_selected"] is False
    sample = effective["alerts"][0]
    assert sample["dispatch_result"] == {**info["dispatch_result"], "noise": False}
    assert sample["attributes_selected"] and sample["matched_at"] == START + 11
    assert sample["notice_appointees"] == [10] and sample["dispatch_evaluation"]["notification"]["source"] == "dispatch"
    assert doc == before


def test_legacy_missing_snapshot_and_unknown_outcome(query):
    doc = document()
    info = doc["extra_info"]["matched_rule_info"]
    del info["history_complete"], info["rule_snaps"]
    row = info["matched_rules"][0]
    del row["matched_at"]
    row["action_types"] = []
    info["dispatch_result"] = {"noise": True}
    data, _ = query([doc])
    rule = data["groups"][0]["rules"][0]
    assert rule["history_missing"] and not rule["alerts"] and not rule["suppressed_alerts"]
    sample = rule["unknown_alerts"][0]
    assert sample["dispatch_result"] == {"noise": True}
    assert "matched_at" not in sample and "attributes_selected" not in sample
    assert not sample["history_complete"]
    assert data["meta"]["partial_reasons"] == ["old_snapshot_missing", "snapshot_incomplete"]


def test_partial_noise_and_legacy_ai_keep_their_own_evidence(query):
    doc = document()
    info = doc["extra_info"]["matched_rule_info"]
    row = info["matched_rules"][0]
    info["matched_rules"].extend(
        [
            {
                **row,
                "rule_id": 12,
                "action_types": ["noise"],
                "noise_scopes": ["ai"],
                "suppressed_noise_scopes": {"dispatch": "ordinary_at_same_priority"},
            },
            {**row, "rule_id": 13, "action_types": [], "suppressed_actions": {"ai_analysis": "noise_won"}},
        ]
    )
    snap = info["rule_snaps"]["11"]
    info["rule_snaps"]["12"] = {**snap, "id": 12, "actions": [{"action_type": "noise", "is_enabled": True}]}
    info["rule_snaps"]["13"] = {
        **snap,
        "id": 13,
        "actions": [{"action_type": "ai_analysis", "is_enabled": True, "user_groups": [15]}],
    }
    info["dispatch_result"]["noise_scopes"] = ["ai"]
    data, _ = query([doc])
    group = data["groups"][0]
    _, noise, ai = group["rules"]
    assert data["meta"]["returned_alert_count"] == 1 and group["alerts_count"] == 2
    assert not noise["suppressed_alerts"] and noise["alerts"][0]["noise_scopes"] == ["ai"]
    assert noise["alerts"][0]["suppressed_noise_scopes"] == {"dispatch": "ordinary_at_same_priority"}
    assert ai["dispatch_config"]["ai_analysis"] == {"user_groups": [15]}
    assert ai["suppressed_alerts"][0]["suppressed_actions"] == {"ai_analysis": "noise_won"}


@pytest.mark.parametrize("fields", [{"alert_severity": 1}, {"additional_tags": [{"key": "team", "value": "orders"}]}])
def test_suppressed_ai_does_not_prove_unrecorded_attribute_decision(query, fields):
    doc = document()
    info = doc["extra_info"]["matched_rule_info"]
    info["matched_rules"][0].update(action_types=[], suppressed_actions={"ai_analysis": "higher_priority_same_type"})
    info["rule_snaps"]["11"].update(actions=[{"action_type": "ai_analysis", "is_enabled": True}], **fields)
    data, _ = query([doc])
    rule = data["groups"][0]["rules"][0]
    assert not rule["suppressed_alerts"]
    assert rule["unknown_alerts"][0]["suppressed_actions"] == {"ai_analysis": "higher_priority_same_type"}
    assert data["meta"]["partial_reasons"] == ["snapshot_incomplete"]


def test_shield_managed_alert_with_no_evaluation_was_not_executed(query):
    data, requests = query([{**document(), "shield_end_close": True, "extra_info": {}}])
    assert not data["groups"] and data["meta"]["history_complete"]
    assert "shield_end_close" in requests[0][1]["_source"]


@pytest.mark.parametrize(
    ("extra", "reasons"),
    [
        ({}, ["old_snapshot_missing"]),
        ({"dispatch_evaluation": {"status": "failed"}}, ["evaluation_failed"]),
        ({"dispatch_evaluation": {"status": "not_executed"}}, []),
        ({"dispatch_evaluation": {"status": "unmatched"}, "matched_rule_info": {"history_complete": True}}, []),
        ({"matched_rule_info": {"history_complete": False}}, ["snapshot_incomplete"]),
    ],
)
def test_empty_and_partial_history_are_distinct(query, extra, reasons):
    data, _ = query([{**document(), "extra_info": extra}])
    assert data["groups"] == [] and data["meta"]["partial_reasons"] == reasons
    assert data["meta"]["history_complete"] is (not reasons)


def test_limit_after_filter_keeps_all_hits_and_reports_only_real_overflow(query, monkeypatch):
    a, b, c = document("1"), document("2"), document("3")
    info = c["extra_info"]["matched_rule_info"]
    info["matched_rules"].append({**info["matched_rules"][0], "group_id": 8, "rule_id": 12})
    info["rule_snaps"]["12"] = {**info["rule_snaps"]["11"], "assign_group_id": 8, "id": 12, "bk_biz_id": 0}
    data, _ = query([a, b, c], max_alert_count=1, assign_group_ids=[8])
    assert [g["group_id"] for g in data["groups"]] == [8]
    assert data["meta"]["history_complete"] and not data["meta"]["truncated"]
    data, _ = query([a, b, c], max_alert_count=1, assign_group_ids=[])
    assert len(data["groups"]) == 2 and data["meta"]["returned_alert_count"] == 1
    assert data["meta"]["partial_reasons"] == ["alert_limit"]
    monkeypatch.setattr(history, "SCAN_LIMIT", 2)
    exact, _ = query([a, b])
    assert not exact["meta"]["truncated"]
    overflow, _ = query([a, b, c], assign_group_ids=[9])
    assert not overflow["groups"] and overflow["meta"]["truncated"]
    assert overflow["meta"]["partial_reasons"] == ["scan_limit"]


@pytest.mark.parametrize("partial", [{"timed_out": True}, {"_shards": {"failed": 1}}])
def test_partial_search_cannot_claim_empty_window(query, partial):
    data, _ = query({**partial, "hits": {"hits": []}})
    assert data["meta"]["partial_reasons"] == ["search_partial"]
    assert not data["meta"]["history_complete"]

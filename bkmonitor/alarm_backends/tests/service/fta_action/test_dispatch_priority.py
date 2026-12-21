"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from fakeredis import FakeRedis

from alarm_backends.core.alert import Alert
from alarm_backends.core.cache.assign import AssignCacheManager
from alarm_backends.service.alert.enricher.rule_assign import AssignInfoEnricher
from alarm_backends.service.alert.manager.checker.upgrade import UpgradeChecker
from alarm_backends.service.fta_action.tasks.alert_assign import AlertAssigneeManager, BackendAssignMatchManager
from bkmonitor.action.alert_assign import AlertAssignMatchManager
from bkmonitor.documents import AlertDocument
from bkmonitor.models import AlertAssignGroup, AlertAssignRule
from bkmonitor.utils.cache import InstanceCache
from bkmonitor.utils.local import local
from bkmonitor.utils.range import load_condition_instance
from constants.action import AssignMode


def rule(rule_id, priority, *actions, **fields):
    return {
        "id": rule_id,
        "assign_group_id": priority,
        "priority": priority,
        "group_name": str(priority),
        "conditions": [],
        "actions": list(actions),
        "is_enabled": True,
        "user_groups": [],
        **fields,
    }


def action(kind, **options):
    return {"action_type": kind, "is_enabled": True, **options}


def alert():
    return SimpleNamespace(
        id="alert",
        alert_name="test",
        severity=3,
        strategy=None,
        labels=[],
        dimensions=[],
        origin_alarm=None,
        extra_info={},
        assign_tags=[],
        duration=600,
        event=SimpleNamespace(bk_biz_id=2, metric=[], tags=[], bk_host_id=7),
    )


def run_preview(tiers, **options):
    manager = AlertAssignMatchManager(alert(), group_rules=tiers, **options)
    manager.run_match()
    return manager


def cache_rules(monkeypatch, tiers):
    cache = Mock()
    manager = AssignCacheManager
    priorities = [rules[0]["priority"] for rules in tiers]
    values = {manager.BIZ_CACHE_KEY_TEMPLATE.format(bk_biz_id=2): json.dumps(priorities)}
    for priority, rules in zip(priorities, tiers):
        values[manager.PRIORITY_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, priority=priority)] = json.dumps([priority])
        values[manager.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, group_id=priority)] = json.dumps(rules)
    cache.get.side_effect = values.get
    cache.mget.side_effect = lambda keys: [values.get(key) for key in keys]
    monkeypatch.setattr(local, "assign_cache", {})
    monkeypatch.setattr(manager, "cache", cache)
    return cache, values


@pytest.mark.parametrize("runtime", [False, True])
def test_each_type_wins_its_own_tier(monkeypatch, runtime):
    tiers = [
        [
            rule(1, 100, action("notice"), user_groups=[1], alert_severity=2),
            rule(2, 100, action("notice"), user_type="follower", user_groups=[2]),
            rule(3, 100, action("noise", noise_scopes=["dispatch"])),
        ],
        [
            rule(
                4, 90, action("ai_analysis", user_groups=[5, 6]), action("notice"), user_groups=[90], alert_severity=1
            ),
            rule(5, 90, action("ai_analysis", user_groups=[6, 7])),
        ],
        [
            rule(
                6,
                80,
                action("ai_analysis", user_groups=[8]),
                action("notice"),
                {"action_type": "itsm", "action_id": 42},
                user_groups=[4],
            )
        ],
        [rule(7, 70, action("noise"))],
    ]
    if runtime:
        cache, _ = cache_rules(monkeypatch, tiers)
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={})
        manager.run_match()
        assert cache.mget.call_count == 4  # 首层和后续批次各读一次目录、一次规则。
    else:
        manager = run_preview(tiers, explain=True)
    result = manager.matched_rule_info
    assert result["notice_appointees"] == [1]
    assert result["follow_groups"] == [2]
    assert result["itsm_actions"] == {42: [4]}
    assert result["dispatch_result"] == {"ai_analysis": {"user_groups": [5, 6, 7]}, "noise": False}
    assert result["severity"] == 2
    effective_ids = {"1", "2", "4", "5", "6"}
    assert set(manager.alert.extra_info["rule_snaps"]) == effective_ids
    assert set(result["rule_snaps"]) == effective_ids
    audit = {hit["rule_id"]: hit for hit in result["matched_rules"]}
    assert audit[3]["suppressed_actions"] == {"noise": "ordinary_at_same_priority"}
    assert audit[6]["action_types"] == ["itsm"]
    assert audit[6]["suppressed_actions"] == {
        "ai_analysis": "higher_priority_same_type",
        "notice": "higher_priority_same_type",
    }
    if not runtime:
        assert audit[7]["suppressed_actions"] == {"noise": "higher_priority_ordinary"}


def test_high_noise_stops_runtime_and_explains_lower_candidates_in_preview(monkeypatch):
    tiers = [
        [rule(1, 100, action("noise")), rule(2, 100, action("itsm", action_id=7, is_enabled=False))],
        [rule(3, 90, action("notice"), action("ai_analysis", user_groups=[4]), user_groups=[3])],
    ]
    cache, _ = cache_rules(monkeypatch, tiers)
    runtime = BackendAssignMatchManager(alert(), cmdb_attrs={})
    runtime.run_match()
    assert "history_complete" not in runtime.matched_rule_info
    assert cache.mget.call_count == 2
    assert not any("priority_2_90" in key for call in cache.mget.call_args_list for key in call.args[0])
    preview = run_preview(tiers, explain=True)
    for manager in (runtime, preview):
        assert [match.rule_id for match in manager.matched_rules] == [1]
        assert manager.matched_rule_info["dispatch_result"] == {
            "ai_analysis": None,
            "noise": False,
            "noise_scopes": ["dispatch", "ai"],
        }
        assert not manager.get_notice_user_groups() and not manager.get_itsm_actions()
    assert preview.matched_rule_info["matched_rules"][-1]["suppressed_actions"] == {
        "notice": "noise_won",
        "ai_analysis": "noise_won",
    }


def test_new_alert_freezes_suppressed_config_without_adding_it_to_runtime_snapshots(monkeypatch):
    configured = [{"field": "dynamic_group", "method": "eq", "value": ["storage"]}]
    resolved = [{"field": "bk_host_id", "method": "eq", "value": list(range(3000))}]
    suppressed = rule(
        2, 10, action("ai_analysis", user_groups=[41]), conditions=resolved, configured_conditions=configured
    )
    tiers = [
        [rule(1, 20, action("noise", remark="maintenance"))],
        [suppressed, rule(3, 10, action("notice"), conditions=[{"field": "alert.name", "value": ["other"]}])],
    ]
    cache, _ = cache_rules(monkeypatch, tiers)
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.get_backend_cmdb_attrs", lambda _: {})
    alarm = Alert(
        {
            "id": "alert-id",
            "alert_name": "test",
            "severity": 2,
            "begin_time": 10,
            "create_time": 10,
            "latest_time": 10,
            "first_anomaly_time": 10,
            "event": {"bk_biz_id": 2, "bk_host_id": 7, "metric": [], "tags": []},
            "extra_info": {"custom": "kept"},
        }
    )
    alarm._is_new = True
    AssignInfoEnricher([alarm]).enrich()
    stored = alarm.to_document().to_dict()
    record = stored["extra_info"]["matched_rule_info"]
    assert stored["extra_info"]["custom"] == "kept"
    assert stored["extra_info"]["dispatch_evaluation"]["status"] == "matched"
    assert record["history_complete"] is True
    # 无方向的存量噪声规则仍需让只认 noise 的执行端停发。新端只按方向处理。
    assert record["dispatch_result"] == {"ai_analysis": None, "noise": True, "noise_scopes": ["dispatch", "ai"]}
    assert not alarm.is_dispatch_noise and alarm.is_dispatch_suppressed
    assert {item["key"] for item in stored["assign_tags"]} == {"is_ai_suppressed", "is_dispatch_suppressed"}
    assert set(record["rule_snaps"]) == {"1", "2"}
    assert record["rule_snaps"]["2"]["actions"] == [action("ai_analysis", user_groups=[41])]
    assert record["rule_snaps"]["2"]["configured_conditions"] == configured
    assert "conditions" not in record["rule_snaps"]["2"]
    assert record["matched_rules"][-1] == {
        "rule_id": 2,
        "group_id": 10,
        "group_name": "10",
        "priority": 10,
        "matched_at": ANY,
        "action_types": [],
        "suppressed_actions": {"ai_analysis": "noise_won"},
    }
    assert not record["notice_appointees"] and not record["itsm_actions"]

    # 变更当前规则后，重载告警不重建快照，也不产生第二条流水。
    suppressed["actions"] = [action("notice")]
    updated_cache, _ = cache_rules(monkeypatch, tiers)
    reloaded = Alert(stored)
    AssignInfoEnricher([reloaded]).enrich()
    assert reloaded.get_extra_info("matched_rule_info") == record
    assert not reloaded.logs
    updated_cache.get.assert_not_called()
    assert cache.mget.call_count == 4


def test_reserved_tags_alone_do_not_claim_an_attribute_decision(monkeypatch):
    cache_rules(monkeypatch, [[rule(1, 100, action("notice"), additional_tags=[{"key": "is_noise", "value": "true"}])]])
    manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=True)
    manager.run_match()
    assert "attributes_selected" not in manager.matched_rule_info["matched_rules"][0]
    assert manager.matched_rule_info["additional_tags"] == []


def test_group_match_time_belongs_to_first_hit_in_this_alert_only(monkeypatch):
    tiers = [
        [
            rule(1, 100, action("notice"), alert_severity=1),
            rule(2, 100, action("noise"), assign_group_id=101),
            rule(3, 100, action("notice")),
        ],
        [rule(4, 90, action("ai_analysis", user_groups=[7]), alert_severity=3)],
    ]
    cache_rules(monkeypatch, tiers)
    clock = Mock(side_effect=[1001, 1002, 1003, 2001, 2002, 2003])
    monkeypatch.setattr("bkmonitor.action.alert_assign.time", SimpleNamespace(time=clock))
    for base in (1000, 2000):
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=True)
        manager.run_match()
        info = manager.matched_rule_info
        first, noise, same_group, lower = info["matched_rules"]
        assert first["matched_at"] == same_group["matched_at"] == base + 1
        assert noise["matched_at"] == base + 2
        assert noise["noise_scopes"] == ["ai"]
        assert noise["suppressed_noise_scopes"] == {"dispatch": "ordinary_at_same_priority"}
        assert lower["matched_at"] == base + 3
        assert lower["suppressed_actions"] == {"ai_analysis": "noise_won"}
        assert first["attributes_selected"] is True
        assert lower["attributes_selected"] is False
        assert all("matched_at" not in snap for snap in info["rule_snaps"].values())
    runtime = BackendAssignMatchManager(alert(), cmdb_attrs={})
    runtime.run_match()
    for manager in (runtime, run_preview(tiers, explain=True)):
        assert all("matched_at" not in row for row in manager.matched_rule_info["matched_rules"])


@pytest.mark.parametrize(
    ("mode", "groups", "rules", "expected"),
    [
        (["by_rule"], [9], [], ("none", [], [])),
        (None, [9], [], ("strategy", [9], [])),
        (None, [], [], ("strategy", [], [])),
        (None, None, [], None),
        (["only_notice"], [9], [rule(1, 10, action("noise"))], ("strategy", [9], [])),
        (["by_rule", "only_notice"], [9], [], ("strategy", [9], [])),
        (["by_rule", "only_notice"], [9], [rule(1, 10, action("ai_analysis"))], ("strategy", [9], [])),
        (["by_rule", "only_notice"], [9], [rule(1, 10, action("noise", noise_scopes=["ai"]))], ("strategy", [9], [])),
        (["by_rule", "only_notice"], [9], [rule(1, 10, action("noise"))], ("suppressed", [], [])),
        (["by_rule", "only_notice"], [9], [rule(1, 10, action("itsm", action_id=4))], ("dispatch", [], [])),
        (["by_rule", "only_notice"], [9], [rule(1, 10)], ("dispatch", [], [])),
        (
            ["by_rule", "only_notice"],
            [9],
            [rule(1, 10, action("notice"), user_type="follower", user_groups=[8])],
            ("dispatch", [], [8]),
        ),
        (
            ["by_rule", "only_notice"],
            [9],
            [rule(1, 10, action("notice"), user_groups=[7, 7]), rule(2, 10, action("noise"))],
            ("dispatch", [7], []),
        ),
    ],
)
def test_new_alert_records_ordinary_notice_source(monkeypatch, mode, groups, rules, expected):
    cache_rules(monkeypatch, [rules] if rules else [])
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.get_backend_cmdb_attrs", lambda _: {})
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.AlertAssignee", Mock())
    monkeypatch.setattr(AlertAssigneeManager, "get_origin_notice_users", lambda _: [])
    notice = {"options": {"assign_mode": mode}}
    if groups is not None:
        notice["user_groups"] = groups
    alarm = Alert(
        {
            "id": "example",
            "severity": 2,
            "begin_time": 10,
            "create_time": 10,
            "latest_time": 10,
            "first_anomaly_time": 10,
            "event": {"bk_biz_id": 2, "metric": [], "tags": []},
            "extra_info": {"strategy": {"id": 1, "scenario": "os", "notice": notice}},
        }
    )
    alarm._is_new = True
    AssignInfoEnricher([alarm]).enrich_alert(alarm)
    stored = alarm.to_document(include_all_fields=False).to_dict()
    evaluation = stored["extra_info"]["dispatch_evaluation"]
    assert evaluation["status"] == ("matched" if rules else "unmatched")
    if expected is None:
        assert "notification" not in evaluation
    else:
        source, main, followers = expected
        assert evaluation["notification"] == {"source": source, "user_groups": main, "follow_groups": followers}
    reloaded = Alert(stored)
    AssignInfoEnricher([reloaded]).enrich()
    assert reloaded.get_extra_info("dispatch_evaluation") == evaluation


def test_history_read_failure_preserves_winning_noise_and_marks_partial_history(monkeypatch):
    tiers = [[rule(1, 20, action("noise"))], [rule(2, 10, action("notice"))]]
    cache, values = cache_rules(monkeypatch, tiers)
    broken_key = AssignCacheManager.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, group_id=10)

    def read_batch(keys):
        if broken_key in keys:
            cache.get.side_effect = ConnectionError("cache unavailable")
            cache.mget.side_effect = ConnectionError("cache unavailable")
            raise ConnectionError("cache unavailable")
        return [values.get(key) for key in keys]

    cache.mget.side_effect = read_batch
    manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=True)
    manager.run_match()
    assert manager.matched_rule_info["history_complete"] is False
    assert manager.matched_rule_info["dispatch_result"] == {
        "ai_analysis": None,
        "noise": False,
        "noise_scopes": ["dispatch", "ai"],
    }
    assert [item["rule_id"] for item in manager.matched_rule_info["matched_rules"]] == [1]
    assert set(manager.alert.extra_info["rule_snaps"]) == {"1"}
    assert not manager.get_notice_user_groups() and not manager.get_itsm_actions()
    assert cache.get.call_count == 2  # 全局和业务优先级各读一次，缓存断开后不再回读。


def test_invalid_condition_of_suppressed_rule_does_not_block_lower_ai(monkeypatch):
    tiers = [
        [rule(1, 30, action("notice"), user_groups=[31])],
        [rule(2, 20, action("notice"), conditions=[None])],
        [rule(3, 10, action("ai_analysis", user_groups=[41]))],
    ]
    cache_rules(monkeypatch, tiers)
    manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=True)
    manager.run_match()
    assert manager.matched_rule_info["history_complete"] is False
    assert manager.matched_rule_info["notice_appointees"] == [31]
    assert manager.matched_rule_info["dispatch_result"]["ai_analysis"] == {"user_groups": [41]}
    assert {hit["rule_id"] for hit in manager.matched_rule_info["matched_rules"]} == {1, 3}


def test_unreadable_lower_group_in_same_batch_preserves_noise_winner(monkeypatch):
    tiers = [
        [rule(1, 100, action("notice"), is_enabled=False)],
        [rule(2, 90, action("noise"))],
        [rule(3, 80, action("notice"))],
    ]
    _, values = cache_rules(monkeypatch, tiers)
    values[AssignCacheManager.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, group_id=80)] = "1"
    for history in (False, True):
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=history)
        manager.run_match()
        assert manager.matched_rule_info["dispatch_result"]["noise_scopes"] == ["dispatch", "ai"]
        if history:
            assert manager.matched_rule_info["history_complete"] is False


def test_cold_tiers_use_bulk_reads_and_warm_alert_reuses_global_and_business_rules(monkeypatch):
    tiers = [[rule(n, n, action("notice"), user_groups=[n])] for n in range(5, 0, -1)]
    cache, values = cache_rules(monkeypatch, tiers)
    config = AssignCacheManager
    values[config.BIZ_CACHE_KEY_TEMPLATE.format(bk_biz_id=0)] = "[1]"
    values[config.PRIORITY_CACHE_KEY_TEMPLATE.format(bk_biz_id=0, priority=1)] = "[91]"
    global_rule = rule(91, 1, action("ai_analysis", user_groups=[9]))
    values[config.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=0, group_id=91)] = json.dumps([global_rule])
    for _ in range(2):
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={})
        manager.run_match()
        assert manager.matched_rule_info["notice_appointees"] == [5]
        assert manager.matched_rule_info["dispatch_result"]["ai_analysis"] == {"user_groups": [9]}
        assert config.get_assign_groups_by_priority(2, 1) == {1, 91}
        assert config.get_assign_rules_by_group(2, 91) == [global_rule]
    assert cache.get.call_count == 3  # 全局优先级一次，业务优先级按既有契约每条告警读一次。
    assert cache.mget.call_count == 4  # 首条告警两批各两次；第二条告警全量复用。


def test_in_process_cache_supports_the_same_bulk_lookup(monkeypatch):
    _, values = cache_rules(monkeypatch, [[rule(1, 10, action("noise"))]])
    cache = InstanceCache()
    for key, value in values.items():
        cache.set(key, value)
    monkeypatch.setattr(AssignCacheManager, "cache", cache)
    manager = BackendAssignMatchManager(alert(), cmdb_attrs={})
    manager.run_match()
    assert manager.matched_rule_info["dispatch_result"]["noise_scopes"] == ["dispatch", "ai"]


def test_warm_matching_skips_lower_tiers_but_preserves_history_and_new_priorities(monkeypatch):
    tiers = [
        [rule(1, 100, action("notice"), user_groups=[1])],
        [rule(2, 90, action("ai_analysis", user_groups=[2]))],
        [rule(3, 80, action("notice"), user_groups=[3])],
    ]
    _, values = cache_rules(monkeypatch, tiers)

    def match(*, history=False):
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={}, record_history=history)
        visited = Mock(wraps=manager.make_rule_match)
        monkeypatch.setattr(manager, "make_rule_match", visited)
        manager.run_match()
        return manager, [call.args[0]["id"] for call in visited.call_args_list]

    first, visited = match(history=True)
    assert visited == [1, 2, 3]
    fast, visited = match()
    assert visited == [1, 2]
    assert fast.get_notice_user_groups() == {1}
    assert fast.matched_rule_info["dispatch_result"] == first.matched_rule_info["dispatch_result"]
    historical, visited = match(history=True)
    assert visited == [1, 2, 3]
    assert historical.matched_rule_info == first.matched_rule_info

    config = AssignCacheManager
    values[config.BIZ_CACHE_KEY_TEMPLATE.format(bk_biz_id=2)] = json.dumps([100, 90, 80, 70])
    values[config.PRIORITY_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, priority=70)] = "[70]"
    values[config.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, group_id=70)] = json.dumps(
        [rule(4, 70, action("itsm", action_id=4))]
    )
    changed, visited = match()
    assert visited == [1, 2, 3, 4]
    assert changed.get_itsm_actions() == {4: []}


def test_compiled_equal_values_are_only_read_when_the_condition_is_reached():
    config = [
        [{"field": "name", "method": "eq", "value": ["example"]}],
        [{"field": "ip", "method": "neq", "value": [{}]}],
    ]
    condition = load_condition_instance(config, False, cache_eq_values=True)
    assert condition.is_match({"name": "example"})
    assert not condition.is_match({"name": "other"})


def test_default_equal_condition_reflects_changes_to_configured_values():
    values = ["first"]
    condition = load_condition_instance([[{"field": "name", "method": "eq", "value": values}]])
    assert condition.is_match({"name": "first"})
    values[:] = ["second"]
    assert condition.is_match({"name": "second"})
    assert not condition.is_match({"name": "first"})


def test_warm_ai_match_keeps_lower_legacy_attributes(monkeypatch):
    cache_rules(monkeypatch, [[rule(1, 100, action("ai_analysis"))], [rule(2, 90, alert_severity=1)]])
    for _ in range(2):
        manager = BackendAssignMatchManager(alert(), cmdb_attrs={})
        manager.run_match()
        assert manager.matched_rule_info["severity"] == 1
        assert [item.rule_id for item in manager.matched_rules] == [1, 2]


@pytest.mark.parametrize("method", ["eq", "neq"])
def test_batch_condition_reuses_config_values_but_matches_each_alert(monkeypatch, method):
    condition = {"field": "alert.name", "method": method, "value": ["test"]}
    cached_rule = rule(1, 100, action("notice"), conditions=[condition], user_groups=[1])
    _, values = cache_rules(monkeypatch, [[cached_rule]])

    def matches(name):
        sample = alert()
        sample.alert_name = name
        manager = BackendAssignMatchManager(sample, cmdb_attrs={}, record_history=True)
        manager.run_match()
        return bool(manager.matched_rules)

    assert matches("test") == (method == "eq")
    assert matches("other") == (method == "neq")

    condition["value"] = ["other"]
    key = AssignCacheManager.GROUP_CACHE_KEY_TEMPLATE.format(bk_biz_id=2, group_id=100)
    values[key] = json.dumps([cached_rule])
    AssignCacheManager.clear()
    assert matches("test") == (method == "neq")
    assert matches("other") == (method == "eq")


@pytest.mark.parametrize("notice_actions", [[], [action("notice", is_enabled=False)]])
def test_legacy_itsm_requires_enabled_notice_to_use_rule_groups(notice_actions):
    itsm = rule(1, 20, {"action_type": "itsm", "action_id": 42}, *notice_actions, user_groups=[1])
    manager = run_preview([[itsm]])
    assert manager.matched_rules[0].overrides_notice
    assert not manager.get_notice_user_groups()
    assert manager.get_itsm_actions() == {42: []}

    manager = run_preview([[itsm], [rule(2, 10, action("notice"), user_groups=[2])]])
    assert manager.get_notice_user_groups() == {2}
    assert manager.get_itsm_actions() == {42: []}


@pytest.mark.parametrize("actions", [[], [action("notice", is_enabled=False)]])
def test_empty_legacy_rule_keeps_strategy_notice_suppressed(actions):
    empty = rule(1, 100, *actions, user_groups=[8])
    manager = run_preview([[empty]])
    assert [hit.rule_id for hit in manager.matched_rules] == [1]
    assert manager.matched_rules[0].overrides_notice
    assert not manager.get_notice_user_groups()
    assert manager.matched_rule_info["matched_rules"][0]["action_types"] == []
    assert "1" in manager.new_rule_snaps

    only_default = run_preview([[empty]], assign_mode=[AssignMode.ONLY_NOTICE])
    assert not only_default.matched_rules


def test_empty_legacy_rule_allows_lower_actions_and_keeps_first_tier_attributes():
    empty = rule(1, 100)
    ai = rule(2, 90, action("ai_analysis", user_groups=[9]))
    notice = rule(3, 80, action("notice"), user_groups=[8], alert_severity=1)
    manager = run_preview([[empty], [ai], [notice]])
    assert manager.get_notice_user_groups() == {8}
    assert manager.matched_rule_info["dispatch_result"]["ai_analysis"] == {"user_groups": [9]}
    assert manager.matched_rule_info["severity"] == manager.origin_severity

    noise = run_preview([[empty], [rule(4, 90, action("noise"))]])
    assert noise.matched_rule_info["dispatch_result"]["noise_scopes"] == ["dispatch", "ai"]
    assert noise.matched_group_info["group_id"] == 90


def test_pure_ai_does_not_override_strategy_notice_or_claim_legacy_attributes():
    ai = rule(1, 30, action("ai_analysis", user_groups=[]), user_groups=[8])
    manager = run_preview([[ai]])
    assert manager.matched_rule_info["dispatch_result"] == {"ai_analysis": {"user_groups": []}, "noise": False}
    assert not manager.matched_rules[0].overrides_notice
    assert manager.matched_rule_info["severity"] == 0
    assert not manager.get_notice_user_groups()
    receiver = AlertAssigneeManager.__new__(AlertAssigneeManager)
    receiver.is_matched = True
    receiver.overrides_notice = manager.matched_rules[0].overrides_notice
    receiver.origin_notice_users_object = Mock()
    receiver.origin_notice_users_object.get_assignee_by_user_groups.return_value = ["strategy-owner"]
    assert receiver.get_assignees() == ["strategy-owner"]

    tag = {"key": "team", "value": "storage"}
    manager = run_preview(
        [[ai], [rule(2, 20, additional_tags=[tag, {"key": "is_noise", "value": "true"}], alert_severity=1)]]
    )
    assert manager.matched_rule_info["additional_tags"] == [tag]
    assert manager.matched_rule_info["severity"] == 1


def test_ai_result_uses_groups_from_effective_ai_rules_only():
    manager = run_preview(
        [
            [rule(1, 100, action("notice"), user_groups=[1])],
            [
                rule(2, 90, action("ai_analysis"), user_groups=[2, 3]),
                rule(3, 90, action("ai_analysis", user_groups=[3, 4]), user_groups=[5]),
                rule(4, 90, action("ai_analysis", user_groups=[]), user_groups=[6]),
                rule(5, 90, action("ai_analysis")),
            ],
            [rule(6, 80, action("ai_analysis"), user_groups=[7])],
        ]
    )
    assert manager.get_notice_user_groups() == {1}
    assert manager.matched_rule_info["dispatch_result"]["ai_analysis"] == {"user_groups": [2, 3, 4]}


def test_skips_disabled_or_unmatched_types_and_reuses_dynamic_groups(monkeypatch):
    condition = {"field": "dynamic_group", "method": "eq", "value": ["group"]}
    tiers = [
        [
            rule(1, 30, action("noise"), conditions=[{"field": "bk_host_id", "method": "eq", "value": ["999"]}]),
            rule(2, 30, action("noise"), is_enabled=False),
        ],
        [rule(3, 20, action("ai_analysis", user_groups=[4]), conditions=[condition])],
    ]
    resolve = Mock(return_value=[7])
    monkeypatch.setattr(AlertAssignMatchManager, "get_host_ids_by_dynamic_groups", resolve)
    shared = {}
    for _ in range(2):
        manager = run_preview(tiers, explain=True, dynamic_group_hosts=shared)
        assert [hit.rule_id for hit in manager.matched_rules] == [3]
        snapshot = manager.new_rule_snaps["3"]
        assert snapshot["configured_conditions"] == [condition]
        assert snapshot["conditions"] == [{"field": "bk_host_id", "method": "eq", "value": [7]}]
    resolve.assert_called_once_with(["group"])
    assert condition["field"] == "dynamic_group"
    assert not run_preview(tiers, assign_mode=[AssignMode.ONLY_NOTICE]).matched_rules


@pytest.mark.django_db
@pytest.mark.parametrize("noise", [action("noise"), action("noise", noise_scopes=["ai"])])
def test_refresh_keeps_configured_dynamic_groups_separate_from_host_conditions(monkeypatch, noise):
    group = AlertAssignGroup.objects.create(name="test", bk_biz_id=2, priority=10)
    dynamic = {"field": "dynamic_group", "method": "eq", "value": ["group-a"]}
    static = {"field": "alert.name", "method": "eq", "value": ["test"]}
    saved = AlertAssignRule.objects.create(
        bk_biz_id=2,
        assign_group_id=group.id,
        conditions=[dynamic, static],
        is_enabled=True,
        actions=[noise],
    )
    monkeypatch.setattr(AssignCacheManager, "cache", FakeRedis())
    monkeypatch.setattr(local, "assign_cache", {})
    monkeypatch.setattr("alarm_backends.core.cache.assign.BusinessManager.all", lambda: [SimpleNamespace(bk_biz_id=2)])
    monkeypatch.setattr("alarm_backends.core.cache.assign.bk_biz_id_to_bk_tenant_id", lambda biz: "tenant")
    lookup = Mock(return_value={"group-a": {"bk_obj_id": "host", "bk_inst_ids": [7]}})
    monkeypatch.setattr("alarm_backends.core.cache.assign.DynamicGroupManager.mget", lookup)
    AssignCacheManager.refresh()
    manager = BackendAssignMatchManager(alert(), cmdb_attrs={})
    manager.run_match()
    snapshot = manager.new_rule_snaps[str(saved.id)]
    assert AssignCacheManager.get_assign_rules_by_group(2, group.id)[0]["configured_conditions"] == [dynamic, static]
    assert snapshot["configured_conditions"] == [dynamic, static]
    assert snapshot["conditions"] == [{"field": "bk_host_id", "method": "eq", "value": [7]}, static]
    lookup.assert_called_once_with(bk_tenant_id="tenant", dynamic_group_ids=["group-a"])

    saved.conditions = [static]
    saved.save()
    AssignCacheManager.refresh()
    AssignCacheManager.clear()
    updated = BackendAssignMatchManager(alert(), cmdb_attrs={})
    updated.rule_snaps = manager.new_rule_snaps
    updated.run_match()
    assert updated.new_rule_snaps[str(saved.id)]["conditions"] == [static]
    assert "configured_conditions" not in updated.new_rule_snaps[str(saved.id)]


def test_tagged_noise_skips_upgrade_check():
    noise = Mock(is_dispatch_noise=True)
    UpgradeChecker.__new__(UpgradeChecker).check(noise)
    noise.to_document.assert_not_called()


def test_ai_only_match_preserves_strategy_upgrade(monkeypatch):
    cache_rules(monkeypatch, [[rule(1, 10, action("ai_analysis", user_groups=[31]))]])
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.get_backend_cmdb_attrs", lambda _: {})
    doc = alert()
    doc.strategy = {"id": 1, "scenario": "os", "notice": {"options": {}}}
    doc.strategy_id = 1
    doc.status = "ABNORMAL"
    alarm = Mock(is_dispatch_noise=False, bk_biz_id=2, id=doc.id, top_event={})
    alarm.to_document.return_value = doc
    checker = UpgradeChecker.__new__(UpgradeChecker)
    checker.need_origin_upgrade = Mock(return_value=True)
    send = Mock()
    monkeypatch.setattr("alarm_backends.service.alert.manager.checker.upgrade.create_actions.delay", send)
    checker.check(alarm)
    checker.need_origin_upgrade.assert_called_once_with(doc, {})
    send.assert_called_once()


@pytest.mark.parametrize("kind", [None, "ai_analysis", "noise"])
def test_legacy_ai_tag_yields_to_explicit_dispatch_without_inventing_receivers(kind):
    tag = {"key": "is_ai_analyze", "value": "true"}
    tiers = [[rule(1, 20, additional_tags=[tag])]]
    if kind:
        tiers.append([rule(2, 10, action(kind))])
    manager = run_preview(tiers)
    result = manager.matched_rule_info
    assert result["additional_tags"] == ([] if kind else [tag])
    assert result["dispatch_result"] == {
        "ai_analysis": {"user_groups": []} if kind == "ai_analysis" else None,
        "noise": False,
        **({"noise_scopes": ["dispatch", "ai"]} if kind == "noise" else {}),
    }


def test_same_tier_notice_only_releases_dispatch_and_lower_itsm():
    tiers = [
        [rule(1, 100, action("notice"), user_groups=[7]), rule(2, 100, action("noise"))],
        [rule(3, 90, action("ai_analysis", alert_chat_ids=["a"], incident_chat_ids=["i"]))],
        [rule(4, 80, action("itsm", action_id=42))],
    ]
    result = run_preview(tiers, explain=True).matched_rule_info
    assert result["notice_appointees"] == [7]
    assert result["itsm_actions"] == {42: []}
    assert result["dispatch_result"] == {"ai_analysis": None, "noise": False, "noise_scopes": ["ai"]}
    assert result["matched_rules"][1]["noise_scopes"] == ["ai"]
    assert result["matched_rules"][1]["suppressed_noise_scopes"] == {"dispatch": "ordinary_at_same_priority"}
    assert result["matched_rules"][2]["suppressed_actions"] == {"ai_analysis": "noise_won"}


def test_dispatch_suppression_keeps_ai_and_merges_only_winning_chat_lists():
    tiers = [
        [rule(1, 100, action("noise", noise_scopes=["dispatch"]))],
        [
            rule(2, 90, action("notice"), action("ai_analysis", alert_chat_ids=["a"], incident_chat_ids=["i"])),
            rule(3, 90, action("ai_analysis", alert_chat_ids=["a", "b"], incident_chat_ids=["j", "i"])),
            rule(4, 90, action("ai_analysis", user_groups=[17])),
        ],
        [rule(5, 80, action("ai_analysis", alert_chat_ids=["other"], incident_chat_ids=["other"]))],
    ]
    result = run_preview(tiers, explain=True).matched_rule_info
    assert result["dispatch_result"] == {
        "ai_analysis": {"alert_chat_ids": ["a", "b"], "incident_chat_ids": ["i", "j"], "user_groups": [17]},
        "noise": False,
        "noise_scopes": ["dispatch"],
    }
    assert result["matched_rules"][1]["suppressed_actions"] == {"notice": "noise_won"}
    assert result["matched_rules"][-1]["suppressed_actions"] == {"ai_analysis": "higher_priority_same_type"}


def test_notice_mode_and_cache_cannot_skip_independent_ai_noise(monkeypatch):
    tiers = [
        [rule(1, 100, action("notice"), user_groups=[8], alert_severity=1)],
        [rule(2, 90, action("noise"))],
    ]
    cache_rules(monkeypatch, tiers)
    only = BackendAssignMatchManager(alert(), assign_mode=[AssignMode.ONLY_NOTICE], cmdb_attrs={}, record_history=True)
    only.run_match()
    assert not only.get_notice_user_groups() and not only.severity
    assert only.matched_rule_info["dispatch_result"]["noise_scopes"] == ["ai"]
    warm = BackendAssignMatchManager(alert(), cmdb_attrs={})
    warm.run_match()
    assert warm.get_notice_user_groups() == {8}
    assert warm.matched_rule_info["dispatch_result"]["noise_scopes"] == ["ai"]


def test_only_notice_evaluates_ai_without_assigning_notice_or_changing_attributes():
    chat = {"alert_chat_ids": ["a"], "incident_chat_ids": ["i"]}
    mixed = rule(1, 100, action("notice"), action("ai_analysis", **chat), user_groups=[8], alert_severity=1)
    result = run_preview([[mixed]], assign_mode=[AssignMode.ONLY_NOTICE], explain=True).matched_rule_info
    assert result["dispatch_result"]["ai_analysis"] == chat
    assert result["severity"] == 0 and not result["notice_appointees"]
    assert result["matched_rules"][0]["suppressed_actions"] == {"notice": "strategy_only_notice"}


@pytest.mark.parametrize("receiver", ["notice", "empty"])
def test_followup_keeps_first_tier_attributes_when_only_ai_is_suppressed(monkeypatch, receiver):
    high = {"key": "team", "value": "high"}
    low = {"key": "team", "value": "low"}
    tiers = [
        [rule(1, 100, action("noise", noise_scopes=["ai"]), alert_severity=1, additional_tags=[high])],
        [
            rule(
                2,
                90,
                actions=[action("notice")] if receiver == "notice" else [],
                user_groups=[8],
                alert_severity=3,
                additional_tags=[low],
            )
        ],
    ]
    cache_rules(monkeypatch, tiers)
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.get_backend_cmdb_attrs", lambda _: {})
    doc = AlertDocument(
        id="alert", alert_name="test", severity=3, event={"bk_biz_id": 2, "tags": [], "metric": []}, extra_info={}
    )
    first = BackendAssignMatchManager(doc, cmdb_attrs={}, record_history=True)
    first.run_match()
    assert doc.severity == 1 and doc.to_dict()["assign_tags"] == [high]
    assert first.matched_rule_info["dispatch_result"]["noise_scopes"] == ["ai"]
    doc.extra_info["matched_rule_info"] = first.matched_rule_info

    # 后续通知沿用建档属性；低层普通通知仍能生效，低层空动作不能抢占默认通知。
    monkeypatch.setattr(AlertAssigneeManager, "get_notice_appointees_object", lambda _: None)
    followup = AlertAssigneeManager(doc, assign_mode=[AssignMode.BY_RULE, AssignMode.ONLY_NOTICE])
    assert doc.severity == 1 and doc.to_dict()["assign_tags"] == [high]
    assert followup.overrides_notice is (receiver == "notice")
    assert followup.match_manager.get_notice_user_groups() == ({8} if receiver == "notice" else set())


def test_followup_cannot_reverse_frozen_ai_decision_or_add_ai_tag(monkeypatch):
    tiers = [
        [rule(1, 100, action("noise", noise_scopes=["ai"]))],
        [rule(2, 90, action("ai_analysis", alert_chat_ids=["a"], incident_chat_ids=["i"]))],
        [rule(3, 80, action("notice"), additional_tags=[{"key": "is_ai_analyze", "value": "true"}])],
    ]
    cache_rules(monkeypatch, tiers)
    monkeypatch.setattr("alarm_backends.service.fta_action.tasks.alert_assign.get_backend_cmdb_attrs", lambda _: {})
    doc = alert()
    doc.is_dispatch_suppressed = False
    doc.assign_tags = [{"key": "is_ai_suppressed", "value": "true"}]
    followup = AlertAssigneeManager(doc, assign_mode=[AssignMode.BY_RULE]).match_manager
    assert [hit.rule_id for hit in followup.matched_rules] == [3]
    assert doc.assign_tags == [{"key": "is_ai_suppressed", "value": "true"}]
    assert "dispatch_evaluation" not in json.loads(followup.get_alert_log()["description"])
    doc.is_dispatch_suppressed = True
    assert AlertAssigneeManager(doc, assign_mode=[AssignMode.BY_RULE]).match_manager is None


def test_only_winning_notice_rule_can_upgrade_and_cached_rules_are_immutable():
    notice = action("notice", upgrade_config={"is_enabled": True, "user_groups": [31], "upgrade_interval": 1})
    tiers = [
        [rule(1, 20, notice, user_groups=[30])],
        [rule(2, 10, notice, action("ai_analysis", user_groups=[32]), user_groups=[33])],
    ]
    manager = run_preview(tiers, notice_type="upgrade")
    assert manager.matched_rule_info["notice_appointees"] == [31]
    assert manager.new_rule_snaps["1"]["last_group_index"] == 0
    assert "last_group_index" not in manager.new_rule_snaps["2"]
    assert "last_group_index" not in tiers[0][0]

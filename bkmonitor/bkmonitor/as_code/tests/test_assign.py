"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

from copy import deepcopy

import pytest
import yaml
from django.test import TestCase

from bkmonitor.action.serializers import AssignRuleSlz, BatchSaveAssignRulesSlz
from bkmonitor.as_code.parse import convert_assign_groups
from bkmonitor.as_code.parse_yaml import AssignGroupRuleParser
from bkmonitor.models import AlertAssignGroup, AlertAssignRule, DutyArrange, UserGroup

TestCase.databases = {"default", "monitor_api"}
pytestmark = pytest.mark.django_db(databases="__all__")
DATA_PATH = "bkmonitor/as_code/tests/data/"


@pytest.fixture()
def setup():
    UserGroup.objects.all().delete()
    DutyArrange.objects.all().delete()
    AlertAssignGroup.objects.all().delete()
    AlertAssignRule.objects.all().delete()


def test_assign_parse():
    with open(f"{DATA_PATH}assign/normal_assign.yaml") as f:
        code_config = yaml.safe_load(f.read())
    notice_group_ids = {"日常运维": 1}
    action_ids = {"test": 23}
    p = AssignGroupRuleParser(2, notice_group_ids=notice_group_ids, action_ids=action_ids)
    code_config = p.check(code_config)
    config = p.parse(code_config)
    assert config
    assert config.get("id") is None
    assert config["bk_biz_id"] == 2
    rule = config["rules"][0]
    assert rule["is_enabled"]
    assert rule["user_groups"] == [1]
    notice_action = rule["actions"][0]
    assert notice_action["action_type"] == "notice"
    assert notice_action["is_enabled"]
    assert notice_action["upgrade_config"]["user_groups"] == [1]
    itsm_action = rule["actions"][1]
    assert itsm_action["action_type"] == "itsm"
    assert itsm_action["action_id"] == 23


@pytest.mark.parametrize(
    "ai", [{}, {"user_groups": []}, {"user_groups": [2]}, {"alert_chat_ids": ["a"], "incident_chat_ids": ["b"]}]
)
def test_assign_ai_export_import_and_save(setup, ai):
    from monitor_web.as_code.resources import ExportConfigResource

    group = AlertAssignGroup.objects.create(name="test", priority=1, bk_biz_id=2, app="test", path="test.yaml")
    original = AlertAssignRule.objects.create(
        assign_group_id=group.id,
        bk_biz_id=2,
        is_enabled=True,
        user_groups=[1],
        conditions=[{"field": "labels", "method": "eq", "condition": "", "value": ["test"]}],
        actions=[{"action_type": "ai_analysis", "is_enabled": True, **ai}],
    )
    groups = {"default": 1, "analysis": 2}
    for name, group_id in groups.items():
        UserGroup.objects.create(id=group_id, name=name, bk_biz_id=2, desc="")
    ((_, filename, content),) = ExportConfigResource.export_assign_groups(2, [group.id])
    exported = yaml.safe_load(content)
    assert "id" not in exported["rules"][0]
    (record,) = convert_assign_groups(2, "test", {filename: exported}, {}, groups, {})
    assert not record["schema_error"] and not record["parse_error"] and not record["validate_error"]
    serializer = record["obj"]
    result = serializer.save(serializer.validated_data)
    assert result["assign_group_id"] == group.id
    saved = AlertAssignRule.objects.get(assign_group_id=group.id)
    if "alert_chat_ids" not in ai:
        assert saved.id == original.id
    assert AssignRuleSlz(saved).data["dispatch_config"]["ai_analysis"] == ai
    assert saved.user_groups == [1]
    assert not any(a["is_enabled"] for a in saved.actions if a["action_type"] == "notice")


def test_ai_only_noise_export_import_preserves_business_conditions(setup):
    from monitor_web.as_code.resources import ExportConfigResource

    group = AlertAssignGroup.objects.create(name="test", priority=1, bk_biz_id=2, app="test", path="test.yaml")
    conditions = [{"field": "labels", "method": "eq", "condition": "", "value": ["test"]}]
    rule = {"is_enabled": True, "conditions": conditions, "dispatch_config": {"noise": True, "noise_scopes": ["ai"]}}
    BatchSaveAssignRulesSlz.save_rules(group, [rule])
    ((_, filename, content),) = ExportConfigResource.export_assign_groups(2, [group.id])
    exported = yaml.safe_load(content)
    assert exported["rules"][0]["conditions"] == conditions
    (record,) = convert_assign_groups(2, "test", {filename: exported}, {}, {}, {})
    assert not record["schema_error"] and not record["parse_error"] and not record["validate_error"]
    serializer = record["obj"]
    serializer.save(serializer.validated_data)
    saved = AlertAssignRule.objects.get(assign_group_id=group.id)
    assert len(saved.conditions) == 2
    assert AssignRuleSlz(saved).data["conditions"] == conditions
    assert AssignRuleSlz(saved).data["dispatch_config"]["noise_scopes"] == ["ai"]


def test_reordered_legacy_ai_rows_keep_notice_and_upgrade_ids(setup):
    from monitor_web.as_code.resources import ExportConfigResource

    group = AlertAssignGroup.objects.create(name="test", priority=1, bk_biz_id=2, app="test", path="test.yaml")
    groups = {"first": 1, "second": 2, "upgrade": 3, "analysis": 4}
    for name, group_id in groups.items():
        UserGroup.objects.create(id=group_id, name=name, bk_biz_id=2, desc="")

    expected = {}
    for receiver, interval in [(1, 30), (2, 30), (1, 60)]:
        upgrade = {"is_enabled": True, "user_groups": [3], "upgrade_interval": interval}
        row = AlertAssignRule.objects.create(
            assign_group_id=group.id,
            bk_biz_id=2,
            is_enabled=True,
            user_groups=[receiver],
            conditions=[{"field": "labels", "method": "eq", "condition": "or", "value": ["test"]}],
            actions=[
                {"action_type": "notice", "is_enabled": True, "upgrade_config": upgrade},
                {"action_type": "ai_analysis", "is_enabled": True, "user_groups": [4]},
            ],
        )
        expected[row.id] = ([receiver], upgrade)

    ((_, filename, content),) = ExportConfigResource.export_assign_groups(2, [group.id])
    exported = yaml.safe_load(content)
    exported["rules"].append(exported["rules"].pop(0))
    # 组内历史禁用的 ITSM 可能缺少套餐 ID，扫描原组时不能让它阻塞其他规则导入。
    AlertAssignRule.objects.create(
        assign_group_id=group.id,
        bk_biz_id=2,
        user_groups=[1],
        conditions=row.conditions,
        actions=[
            {"action_type": "itsm", "is_enabled": False},
            {"action_type": "ai_analysis", "is_enabled": True, "user_groups": [4]},
        ],
    )
    (record,) = convert_assign_groups(2, "test", {filename: exported}, {}, groups, {})
    serializer = record["obj"]
    serializer.save(serializer.validated_data)
    assert {
        row.id: (row.user_groups, row.actions[0]["upgrade_config"])
        for row in AlertAssignRule.objects.filter(assign_group_id=group.id)
    } == expected


@pytest.mark.parametrize("change", ["copy", "receiver", "condition", "other_group", "explicit_id"])
def test_as_code_cannot_create_legacy_ai_from_another_rule(setup, change):
    group = AlertAssignGroup.objects.create(name="test", priority=1, bk_biz_id=2, app="test", path="test.yaml")
    condition = {"field": "labels", "method": "eq", "value": ["test"]}
    original = AlertAssignRule.objects.create(
        assign_group_id=group.id,
        bk_biz_id=2,
        is_enabled=True,
        user_groups=[1],
        conditions=[condition],
        actions=[{"action_type": "ai_analysis", "is_enabled": True}],
    )
    rule = {
        "enabled": True,
        "conditions": [condition],
        "user_groups": ["group"],
        "notice_enabled": False,
        "dispatch_config": {"ai_analysis": {}},
    }
    exported = {"name": "test", "priority": 1, "rules": [rule]}
    filename = "test.yaml"
    if change in ("copy", "explicit_id"):
        exported["rules"].append(deepcopy(rule))
        if change == "explicit_id":
            rule["id"] = original.id
    elif change == "receiver":
        rule["user_groups"] = ["other"]
    elif change == "condition":
        rule["conditions"] = [{**condition, "value": ["other"]}]
    else:
        filename = "other.yaml"
        exported.update(name="other", priority=2)
    (record,) = convert_assign_groups(2, "test", {filename: exported}, {}, {"group": 1, "other": 2}, {})
    assert record["validate_error"] and "dispatch_config" in record["validate_error"].detail
    assert record["obj"] is None


def test_convert_assign(setup):
    with open(f"{DATA_PATH}assign/normal_assign.yaml") as f:
        code_config = yaml.safe_load(f.read())
    notice_group_ids = {"日常运维": 1, "开发": 2}
    action_ids = {"test": 23}
    code_config["rules"][0]["user_groups"] = ["开发"]

    records = convert_assign_groups(
        2,
        "default",
        snippets={},
        configs={"test": code_config},
        notice_group_ids=notice_group_ids,
        action_ids=action_ids,
    )

    assert records
    assert isinstance(records[0]["obj"], BatchSaveAssignRulesSlz)
    result = records[0]["obj"].save(records[0]["obj"].data)
    assign_group = AlertAssignGroup.objects.get(id=result["assign_group_id"])

    assert assign_group.bk_biz_id == 2
    assert AlertAssignRule.objects.all().count() == 1


def test_convert_assign_error(setup):
    with open(f"{DATA_PATH}assign/normal_assign.yaml") as f:
        code_config = yaml.safe_load(f.read())
    notice_group_ids = {"日常运维": 1, "开发": 2}
    action_ids = {"test111": 23}
    code_config["rules"][0]["user_groups"] = ["开发"]

    records = convert_assign_groups(
        2,
        "default",
        snippets={},
        configs={"test": code_config},
        notice_group_ids=notice_group_ids,
        action_ids=action_ids,
    )

    assert records[0]["parse_error"] is not None


def test_assign_unparse():
    """
    测试从DB数据结构转为用户数据
    """

    rule_config = {
        "name": "分派测试",
        "priority": 1,
        "id": 123,
        "rules": [
            {
                "user_groups": [1],
                "enabled": True,
                "conditions": [{"field": "bcs_cluster_id", "value": ["123"], "method": "eq", "condition": "and"}],
                "actions": [
                    {
                        "action_type": "notice",
                        "is_enabled": False,
                        "upgrade_config": {"user_groups": [1], "upgrade_interval": 1440, "is_enabled": True},
                    },
                    {"action_type": "itsm", "is_enabled": True, "action_id": 23},
                ],
                "alert_severity": 1,
                "additional_tags": [{"key": "key1", "value": "123value"}],
                "id": 0,
                "is_enabled": True,
            },
            {
                "user_groups": [1],
                "enabled": True,
                "conditions": [{"field": "bcs_cluster_id", "value": ["123"], "method": "eq", "condition": "and"}],
                "actions": [
                    {
                        "action_type": "notice",
                        "is_enabled": True,
                        "upgrade_config": {"user_groups": [1], "upgrade_interval": 1440, "is_enabled": True},
                    },
                    {"action_type": "itsm", "is_enabled": True, "action_id": 23},
                ],
                "alert_severity": 1,
                "additional_tags": [{"key": "key1", "value": "123value"}],
                "id": 0,
                "is_enabled": True,
            },
        ],
    }
    notice_group_ids = {"日常运维": 1}
    action_ids = {"test": 23}
    p = AssignGroupRuleParser(2, notice_group_ids=notice_group_ids, action_ids=action_ids)
    config = p.unparse(rule_config)
    rule = config["rules"][0]
    assert rule["user_groups"] == ["日常运维"]
    assert rule["notice_enabled"] is False
    upgrade_config = rule["upgrade_config"]
    assert upgrade_config["user_groups"] == ["日常运维"]
    itsm_action = rule["actions"][0]
    assert itsm_action["type"] == "itsm"
    assert itsm_action["name"] == "test"
    assert itsm_action["enabled"]

    last_rule = config["rules"][-1]
    assert "notice_enabled" not in last_rule

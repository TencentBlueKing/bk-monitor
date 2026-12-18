from copy import deepcopy
from unittest.mock import Mock

import pytest
from fta_web.assign.resources import BatchUpdateResource, MatchDebugResource

from bkmonitor.action.serializers.assign import AssignRuleSlz, BatchSaveAssignRulesSlz
from bkmonitor.action.utils import (
    get_action_config_rules,
    get_assign_rule_related_resource_dict,
    get_user_group_assign_rules,
)
from bkmonitor.models import AlertAssignGroup, AlertAssignRule


def make_rule(**kwargs):
    return {
        "conditions": [{"field": "labels", "value": ["test"], "method": "eq"}],
        "actions": [],
        "user_groups": [],
        "is_enabled": True,
        **kwargs,
    }


@pytest.mark.parametrize(
    ("options", "valid"),
    [
        ({"dispatch_config": {"ai_analysis": {"user_groups": []}}}, False),
        ({"dispatch_config": {"ai_analysis": {}}}, False),
        ({"dispatch_config": {"ai_analysis": {"alert_chat_ids": ["a"]}}}, False),
        ({"dispatch_config": {"ai_analysis": {"incident_chat_ids": ["i"]}}}, False),
        ({"dispatch_config": {"ai_analysis": {"alert_chat_ids": [1], "incident_chat_ids": ["i"]}}}, False),
        ({"dispatch_config": {"ai_analysis": {"alert_chat_ids": ["a"], "incident_chat_ids": [" "]}}}, False),
        ({"dispatch_config": {"ai_analysis": {"alert_chat_ids": [], "incident_chat_ids": ["i"]}}}, False),
        (
            {
                "dispatch_config": {
                    "ai_analysis": {"alert_chat_ids": ["a"], "incident_chat_ids": ["i"], "user_groups": [1]}
                }
            },
            False,
        ),
        ({"dispatch_config": {"ai_analysis": {"alert_chat_ids": ["a"], "incident_chat_ids": ["i"]}}}, True),
        ({"dispatch_config": {"noise": True, "noise_scopes": []}}, False),
        ({"dispatch_config": {"noise": True, "noise_scopes": ["unknown"]}}, False),
        ({"dispatch_config": {"noise_scopes": ["dispatch"]}}, False),
        ({"dispatch_config": {"noise": True, "noise_scopes": ["ai"]}}, True),
        ({"dispatch_config": {"ai_analysis": {"user_groups": [0]}}}, False),
        ({"dispatch_config": {"noise": True}}, True),
        ({"dispatch_config": {"noise": True, "ai_analysis": {"user_groups": []}}}, False),
        ({"dispatch_config": {"noise": True}, "actions": [{"action_type": "notice"}], "user_groups": [2]}, False),
        ({"dispatch_config": {"noise": True}, "actions": [{"action_type": "itsm", "action_id": 1}]}, False),
        ({"dispatch_config": {"noise": True}, "actions": [{"action_type": "notice", "is_enabled": False}]}, True),
        ({"dispatch_config": {"ai_analysis": {"user_groups": [1]}}, "actions": [{"action_type": "notice"}]}, False),
        ({"actions": [{"action_type": "notice"}], "user_groups": [1]}, True),
        ({"actions": [{"action_type": "notice"}]}, False),
        ({"dispatch_config": {"noise": True}, "conditions": []}, False),
    ],
)
def test_dispatch_rule_validation(options, valid):
    rule = make_rule(**options)
    detail = AssignRuleSlz(data={"assign_group_id": 1, "bk_biz_id": 2, **rule})
    group = MatchDebugResource.RequestSerializer(data={"bk_biz_id": 2, "rules": [deepcopy(rule)]})
    for serializer in (detail, group):
        assert serializer.is_valid() is valid, serializer.errors


@pytest.mark.django_db
def test_ai_only_noise_roundtrip_and_direction_changes():
    group = AlertAssignGroup.objects.create(name="test", bk_biz_id=2, priority=1)
    common = {"bk_biz_id": 2, "assign_group_id": group.id}
    conditions = [{"field": "labels", "method": "eq", "value": ["test"], "condition": ""}]
    config = {"noise": True, "noise_scopes": ["ai"]}
    detail = AssignRuleSlz(data={**common, **make_rule(conditions=conditions, dispatch_config=config)})
    detail.is_valid(raise_exception=True)
    saved = detail.save()
    protected = saved.conditions
    assert len(protected) == 2
    assert detail.data["conditions"] == conditions
    assert AssignRuleSlz(saved, context={"for_match": True}).data["conditions"] == conditions
    assert not AssignRuleSlz(data={**common, **make_rule(conditions=protected, dispatch_config=config)}).is_valid()

    # 旧表单回存可能重建 noise 动作，丢弃方向。按原 ID 省略扩展配置仍不能扩大降噪范围。
    saved.actions[0].pop("noise_scopes")
    saved.save()
    assert AssignRuleSlz(saved).data["dispatch_config"]["noise_scopes"] == ["ai"]
    BatchUpdateResource().request({**common, "priority": 1, "rules": [make_rule(id=saved.id, conditions=conditions)]})
    saved.refresh_from_db()
    assert saved.actions[0]["noise_scopes"] == ["ai"]
    assert saved.conditions == protected

    def patch(**fields):
        serializer = AssignRuleSlz(saved, data=fields, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        saved.refresh_from_db()

    patch(is_enabled=False)
    assert saved.conditions == protected
    patch(dispatch_config={"noise": True, "noise_scopes": ["dispatch"]})
    assert saved.conditions == conditions
    patch(dispatch_config=config)
    assert saved.conditions == protected
    patch(actions=[{"action_type": "notice"}], user_groups=[1], dispatch_config={"noise": False})
    assert saved.conditions == conditions


def test_legacy_form_combining_duplicate_conditions_keeps_ai_scope():
    from bkmonitor.action.assign_compat import decode_ai_noise_rule, encode_ai_noise_rule

    conditions = [
        {"field": "labels", "method": "eq", "value": ["a"], "condition": ""},
        {"field": "labels", "method": "eq", "value": ["b"], "condition": "or"},
    ]
    original = make_rule(
        conditions=conditions, actions=[{"action_type": "noise", "is_enabled": True, "noise_scopes": ["ai"]}]
    )
    guarded = encode_ai_noise_rule(original)
    # 旧版编辑后只保留第一个分支的保护项，且动作缺少方向。新端仍能还原并完整刷新。
    legacy = deepcopy(guarded)
    legacy["conditions"].pop()
    legacy["actions"][0].pop("noise_scopes")
    assert decode_ai_noise_rule(legacy) == original
    assert encode_ai_noise_rule(legacy) == guarded


@pytest.mark.django_db
def test_dispatch_config_storage_and_legacy_edits():
    group = AlertAssignGroup.objects.create(name="test", bk_biz_id=2, priority=1)
    resource = BatchUpdateResource()
    common = {"bk_biz_id": 2, "assign_group_id": group.id}

    def update(rule):
        return resource.request(request_data={**common, "priority": 1, "rules": [rule]})["rules"][0]

    # 已有用户组规则可回读、原样保存，不能为新规则指定旧用户组。
    old = AlertAssignRule.objects.create(
        **common, **make_rule(actions=[{"action_type": "ai_analysis", "user_groups": [7], "is_enabled": True}])
    )
    rule_id = update(make_rule(id=old.id, dispatch_config={"ai_analysis": {"user_groups": [7]}}))
    instance = AlertAssignRule.objects.get(pk=rule_id)
    assert instance.actions == [{"action_type": "ai_analysis", "user_groups": [7], "is_enabled": True}]
    assert AssignRuleSlz(instance).data["actions"] == []
    assert AssignRuleSlz(instance).data["dispatch_config"] == {"ai_analysis": {"user_groups": [7]}, "noise": False}
    assert AssignRuleSlz(instance, context={"for_match": True}).data["actions"] == instance.actions
    assert get_user_group_assign_rules([7], bk_biz_ids=[2]) == {7: [rule_id]}
    assert get_assign_rule_related_resource_dict([group.id]) == {"user_groups": [7], "action_ids": []}

    switch = AssignRuleSlz(instance, data={"dispatch_config": {"ai_analysis": {}}}, partial=True)
    assert not switch.is_valid()
    instance.actions = [{"action_type": "ai_analysis", "is_enabled": True}]
    instance.save()
    inherit = AssignRuleSlz(instance, data={"user_groups": [8], "dispatch_config": {"ai_analysis": {}}}, partial=True)
    inherit.is_valid(raise_exception=True)
    inherit.save()
    instance.refresh_from_db()
    assert AssignRuleSlz(instance).data["dispatch_config"] == {"ai_analysis": {}, "noise": False}
    assert instance.actions == [{"action_type": "ai_analysis", "is_enabled": True}]
    assert get_user_group_assign_rules([7, 8], bk_biz_ids=[2]) == {8: [rule_id]}
    assert get_assign_rule_related_resource_dict([group.id]) == {"user_groups": [8], "action_ids": []}

    # 旧客户端在新配置提交前已校验完成，真正保存时仍要保留最新的噪声备注。
    legacy_edit = resource.validate_request_data({**common, "priority": 1, "rules": [make_rule(id=rule_id)]})
    update(make_rule(id=rule_id, dispatch_config={"noise": True, "noise_remark": "  planned maintenance "}))
    resource.perform_request(legacy_edit)
    instance.refresh_from_db()
    assert instance.actions == [
        {
            "action_type": "noise",
            "is_enabled": True,
            "remark": "planned maintenance",
            "noise_scopes": ["dispatch", "ai"],
        }
    ]
    assert AssignRuleSlz(instance).data["dispatch_config"] == {
        "ai_analysis": None,
        "noise": True,
        "noise_scopes": ["dispatch", "ai"],
        "noise_remark": "planned maintenance",
    }
    preview = MatchDebugResource.RequestSerializer(data={**common, "rules": [make_rule(id=rule_id)]})
    preview.is_valid(raise_exception=True)
    assert preview.validated_data["rules"][0]["actions"] == instance.actions

    # 单条 PATCH 切换启用状态、清除备注、换回普通通知。
    for patch, expected in [
        ({"is_enabled": False}, instance.actions),
        (
            {"dispatch_config": {"noise": True, "noise_scopes": ["ai"]}},
            [{"action_type": "noise", "is_enabled": True, "noise_scopes": ["ai"]}],
        ),
        ({"dispatch_config": {"noise": True}}, [{"action_type": "noise", "is_enabled": True, "noise_scopes": ["ai"]}]),
        (
            {"dispatch_config": {}, "user_groups": [2], "actions": [{"action_type": "notice"}]},
            [{"action_type": "notice", "is_enabled": True}],
        ),
    ]:
        serializer = AssignRuleSlz(instance, data=patch, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        instance.refresh_from_db()
        assert instance.actions == expected

    # 后台和 AsCode 共用的批量入口支持纯 AI。群 ID 按类别去重，旧表单未带字段时保留。
    chats = {"alert_chat_ids": [" a ", "a"], "incident_chat_ids": ["i", "a"]}
    batch = BatchSaveAssignRulesSlz(
        data={
            **common,
            "priority": 1,
            "name": "test",
            "rules": [make_rule(id=rule_id, dispatch_config={"ai_analysis": chats})],
        }
    )
    batch.is_valid(raise_exception=True)
    batch.save(batch.validated_data)
    instance.refresh_from_db()
    expect = {"alert_chat_ids": ["a"], "incident_chat_ids": ["i", "a"]}
    assert instance.actions == [{"action_type": "ai_analysis", **expect, "is_enabled": True}]
    assert not AssignRuleSlz(
        instance, data={"dispatch_config": {"ai_analysis": {"alert_chat_ids": ["x"]}}}, partial=True
    ).is_valid()
    update(make_rule(id=rule_id))
    instance.refresh_from_db()
    assert AssignRuleSlz(instance).data["dispatch_config"]["ai_analysis"] == expect
    assert get_user_group_assign_rules([7, 8], bk_biz_ids=[2]) == {}


@pytest.mark.parametrize("endpoint", ["batch_update", "match_debug"])
def test_versioned_routes_keep_resource_and_manage_permission(monkeypatch, endpoint):
    from django.urls import resolve
    from fta_web.assign import views

    permissions = Mock()
    monkeypatch.setattr(views, "BusinessActionPermission", permissions)
    view = views.RuleOperateViewSet()
    routes = {route.endpoint: route for route in view.resource_routes}
    for name in (endpoint, f"{endpoint}_v2"):
        match = resolve(f"/rule_operate/{name}/", urlconf="fta_web.assign.urls")
        assert match.func.actions["post"] == name
        assert routes[name].resource_class is routes[endpoint].resource_class
        view.action = name
        view.get_permissions()
        permissions.assert_called_with([views.ActionEnum.MANAGE_RULE])


def test_only_configured_packages_are_reported(monkeypatch):
    # JSON contains 查询由生产 MySQL 执行，返回的整行仍包含 AI/噪声动作。
    queryset = Mock()
    queryset.filter.return_value.values.return_value = [
        {
            "id": 4,
            "actions": [{"action_type": "itsm", "action_id": 1}, {"action_type": "ai_analysis", "user_groups": []}],
        }
    ]
    monkeypatch.setattr(AlertAssignRule.objects, "filter", Mock(return_value=queryset))
    assert get_action_config_rules([1], 2) == {1: [4]}

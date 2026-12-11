"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import re

from django.db import router, transaction
from django.utils.translation import gettext as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from bkmonitor.models import AlertAssignGroup, AlertAssignRule
from constants.action import GLOBAL_BIZ_ID, ActionPluginType, AssignActionType, UserGroupType
from constants.alert import AlertAssignSeverity
from constants.strategy import DATALINK_SOURCE

# 条件字段的分组名展示前缀，如 "[维度]bcs_cluster_id"。
# 分组名仅用于前端选择器的展示别名，随界面语言变化因而无法枚举；一旦被当成 field 提交，
# 与告警实际的维度键（裸键名或 tags./set./module. 前缀）永远匹配不上，导致规则静默不命中。
# 合法 field 不会以方括号开头，故统一剥离。
CONDITION_FIELD_GROUP_PREFIX_REGEX = re.compile(r"^\s*\[[^\[\]]*\]\s*")


class ConditionSerializer(serializers.Serializer):
    field = serializers.CharField(label="匹配字段")
    value = serializers.ListField(label="匹配值", child=serializers.CharField(allow_blank=True))
    method = serializers.ChoiceField(
        label="匹配方法", choices=["eq", "neq", "include", "exclude", "reg", "nreg", "issuperset"], default="eq"
    )
    condition = serializers.ChoiceField(label="复合条件", choices=["and", "or", ""], default="")

    def validate_field(self, value):
        cleaned_value = CONDITION_FIELD_GROUP_PREFIX_REGEX.sub("", value, count=1)
        # 剥离后为空说明 field 本身就只有一个方括号片段，保留原值交由后续匹配处理，避免产生空字段
        return cleaned_value or value


class TagSerializer(serializers.Serializer):
    key = serializers.CharField(label="字段", required=True)
    value = serializers.CharField(label="值", required=True)
    display_key = serializers.CharField(label="字段显示值", default="")
    display_value = serializers.CharField(label="字段值的显示值", default="")

    def validate(self, attrs):
        unsafe_chars = {"<", ">", "&", '"', "'", "`"}
        for value in attrs.values():
            value = set(value)
            if value & unsafe_chars:
                raise ValidationError(detail=_("不能包含特殊字符"))
        return attrs


class UpgradeConfigSerializer(serializers.Serializer):
    is_enabled = serializers.BooleanField(label="是否生效", required=False, default=False)
    user_groups = serializers.ListField(label="告警组", child=serializers.IntegerField(), required=False, default=[])
    upgrade_interval = serializers.IntegerField(label="升级时间", required=False, default=60)

    def to_internal_value(self, data):
        self.initial_data = data
        return super().to_internal_value(data)

    def validate_user_groups(self, value):
        if self.initial_data.get("is_enabled") and not value:
            raise ValidationError(detail=_("请配置告警升级对应的告警通知组"))
        return value

    def validate_upgrade_interval(self, value):
        if self.initial_data.get("is_enabled") and not value:
            raise ValidationError(detail=_("请配置告警升级对应的告警升级时间"))
        return value


class UpgradeConfigField(serializers.JSONField):
    def run_validators(self, value):
        super().run_validators(value)
        if value:
            upgrade_slz = UpgradeConfigSerializer(data=value)
            upgrade_slz.is_valid(raise_exception=True)


class AssignActionSerializer(serializers.Serializer):
    action_type = serializers.ChoiceField(
        label="套餐类型", required=True, choices=[ActionPluginType.ITSM, ActionPluginType.NOTICE]
    )
    upgrade_config = UpgradeConfigField(label="套餐类型", required=False)
    action_id = serializers.IntegerField(label="套餐ID", required=False)
    is_enabled = serializers.BooleanField(label="是否生效", default=True)

    def to_representation(self, instance):
        # 扩展动作由规则序列化器统一投影为 dispatch_config，保留其专属字段。
        if instance["action_type"] in (AssignActionType.AI_ANALYSIS, AssignActionType.NOISE):
            return instance
        return super().to_representation(instance)


class AIAnalysisSerializer(serializers.Serializer):
    # 省略时沿用本条分派规则的告警组，显式空列表表示不指定结果接收组。
    user_groups = serializers.ListField(
        label="分析结果通知组", child=serializers.IntegerField(min_value=1), required=False
    )


class DispatchConfigSerializer(serializers.Serializer):
    ai_analysis = AIAnalysisSerializer(label="AI 分析", allow_null=True, default=None)
    noise = serializers.BooleanField(label="标记为噪声", default=False)
    noise_remark = serializers.CharField(label="噪声规则备注", required=False, allow_blank=True)


def split_dispatch_actions(actions):
    ordinary = []
    dispatch = {"ai_analysis": None, "noise": False}
    for action in actions:
        action_type = action["action_type"]
        if action_type == AssignActionType.AI_ANALYSIS:
            if action.get("is_enabled"):
                dispatch["ai_analysis"] = {"user_groups": action["user_groups"]} if "user_groups" in action else {}
        elif action_type == AssignActionType.NOISE:
            dispatch["noise"] = bool(action.get("is_enabled"))
            if dispatch["noise"] and action.get("remark"):
                dispatch["noise_remark"] = action["remark"]
        else:
            ordinary.append(action)
    return ordinary, dispatch


def normalize_rule_actions(rule, existing_actions=(), existing_user_groups=()):
    """合并客户端显式提交的配置与已存规则，生成缓存和匹配器共用的 actions。"""
    rule = rule.copy()
    ordinary, dispatch = split_dispatch_actions(existing_actions)
    if "actions" in rule:
        # PATCH 会跳过嵌套字段的默认值，但替换整个动作列表时其启用默认值仍为 True。
        ordinary = [{"is_enabled": True, **action} for action in rule["actions"]]
    dispatch = rule.pop("dispatch_config", dispatch)
    ai_analysis = dispatch.get("ai_analysis")
    noise = dispatch.get("noise", False)
    ordinary_enabled = any(action.get("is_enabled", True) for action in ordinary)
    if noise and (ordinary_enabled or ai_analysis is not None):
        raise ValidationError({"dispatch_config": _("噪声不能与其他处理方式同时启用")})
    if not rule.get("user_groups", existing_user_groups) and (ordinary_enabled or (ai_analysis is None and not noise)):
        raise ValidationError({"user_groups": _("请配置告警组")})

    actions = list(ordinary)
    if ai_analysis is not None:
        actions.append({"action_type": AssignActionType.AI_ANALYSIS, "is_enabled": True, **ai_analysis})
    if noise:
        noise_action = {"action_type": AssignActionType.NOISE, "is_enabled": True}
        if dispatch.get("noise_remark"):
            noise_action["remark"] = dispatch["noise_remark"]
        actions.append(noise_action)
    rule.setdefault("user_groups", list(existing_user_groups))
    rule["actions"] = actions
    return rule


class BaseAlertAssignRuleSlz(serializers.Serializer):
    id = serializers.IntegerField(label="主键ID", required=False)
    is_enabled = serializers.BooleanField(label="是否生效", required=False, default=False)
    user_groups = serializers.ListField(label="告警组", child=serializers.IntegerField(), required=False)
    conditions = serializers.ListField(label="分派条件", child=ConditionSerializer(), required=True, allow_empty=False)
    actions = serializers.ListField(label="分派动作", child=AssignActionSerializer(), required=False)
    dispatch_config = DispatchConfigSerializer(label="分派处理配置", required=False)
    alert_severity = serializers.ChoiceField(
        label="告警级别",
        default=AlertAssignSeverity.KEEP,
        choices=[
            AlertAssignSeverity.REMIND,
            AlertAssignSeverity.WARNING,
            AlertAssignSeverity.FATAL,
            AlertAssignSeverity.KEEP,
        ],
    )
    additional_tags = serializers.ListField(label="追加标签", child=TagSerializer(), required=False)


class AssignRuleSlz(serializers.ModelSerializer, BaseAlertAssignRuleSlz):
    bk_biz_id = serializers.IntegerField(label="业务ID", required=True)
    assign_group_id = serializers.IntegerField(label="分派组ID", required=True)
    user_type = serializers.ChoiceField(label="通知人员类型", choices=UserGroupType.CHOICE, default=UserGroupType.MAIN)

    class Meta:
        model = AlertAssignRule
        fields = (
            "id",
            "bk_biz_id",
            "assign_group_id",
            "is_enabled",
            "user_groups",
            "conditions",
            "actions",
            "dispatch_config",
            "alert_severity",
            "additional_tags",
            "user_type",
        )

    def validate(self, attrs):
        if self.instance is None:
            return normalize_rule_actions(attrs)
        normalize_rule_actions(attrs, self.instance.actions, self.instance.user_groups)
        return attrs

    def update(self, instance, validated_data):
        # 旧客户端只更新普通动作，在持锁的最新配置上合并，保留同时提交的扩展配置。
        with transaction.atomic(using=router.db_for_write(AlertAssignRule)):
            instance = AlertAssignRule.objects.select_for_update().get(pk=instance.pk)
            return super().update(
                instance, normalize_rule_actions(validated_data, instance.actions, instance.user_groups)
            )

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not self.context.get("for_match"):
            data["actions"], data["dispatch_config"] = split_dispatch_actions(data["actions"])
        return data

    def validate_actions(self, value):
        for action in value:
            if action["action_type"] != ActionPluginType.NOTICE:
                continue
            if not action.get("upgrade_config", {}).get("is_enabled"):
                continue
            if set(action["upgrade_config"]["user_groups"]) & set(self.initial_data.get("user_groups", [])):
                raise ValidationError(detail=_("通知升级的用户组不能包含第一次接收告警的用户组"))
        return value


class AssignGroupSlz(serializers.ModelSerializer):
    name = serializers.CharField(label="规则组名称", required=True)
    id = serializers.IntegerField(label="分组ID", required=False)
    bk_biz_id = serializers.IntegerField(label="业务ID", required=True)
    priority = serializers.IntegerField(label="优先级", default=0)
    settings = serializers.JSONField(label="属性配置", default={}, required=False)

    class Meta:
        model = AlertAssignGroup
        fields = ("id", "name", "bk_biz_id", "priority", "settings", "source", "update_user", "update_time")

    def validate_priority(self, value):
        query_result = AlertAssignGroup.objects.filter(
            priority=value, bk_biz_id__in=[self.initial_data["bk_biz_id"], GLOBAL_BIZ_ID]
        )
        if self.instance:
            query_result = query_result.exclude(id=self.instance.id)
        if query_result.exists():
            raise ValidationError(detail=_("当前业务下已经存在优先级别为({})的分派规则组，请重新确认").format(value))
        return value

    def validate_name(self, value):
        if value.startswith("集成内置") or value.startswith("Datalink BuiltIn"):
            raise ValidationError(detail="Name starts with 'Datalink BuiltIn' and '集成内置' is forbidden")
        query_result = AlertAssignGroup.objects.filter(
            name=value, bk_biz_id__in=[self.initial_data["bk_biz_id"], GLOBAL_BIZ_ID]
        )
        if self.instance:
            query_result = query_result.exclude(id=self.instance.id)
        if query_result.exists():
            raise ValidationError(detail=_("当前业务下已经存在名称为({})的分派规则组，请重新确认").format(value))
        return value

    def validate(self, attrs):
        if self.instance and self.instance == DATALINK_SOURCE:
            # 数据链路内置策略无法修改
            raise ValidationError(detail="Edit datalink builtin rules is forbidden")
        return super().validate(attrs)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["edit_allowed"] = False if instance.source == DATALINK_SOURCE else True
        return data


class BatchAssignRulesSlz(serializers.Serializer):
    assign_group_id = serializers.IntegerField(label="规则组ID", required=False, default=None)
    priority = serializers.IntegerField(label="优先级", required=False)
    bk_biz_id = serializers.IntegerField(label="业务ID", required=True)
    group_name = serializers.CharField(label="规则组名称", required=False)
    rules = serializers.ListSerializer(label="规则列表", required=False, child=BaseAlertAssignRuleSlz(), default=[])

    def to_internal_value(self, data):
        self.initial_data = data
        internal_data = super().to_internal_value(data)
        for rule in internal_data["rules"]:
            rule.update(
                {
                    "bk_biz_id": internal_data["bk_biz_id"],
                    "assign_group_id": internal_data["assign_group_id"],
                }
            )
        return internal_data

    def validate_priority(self, value):
        """
        优先级校验，同一个业务下的优先级别需要唯一
        """
        query_result = AlertAssignGroup.objects.filter(
            priority=value, bk_biz_id__in=[self.initial_data["bk_biz_id"], GLOBAL_BIZ_ID]
        )
        if self.initial_data.get("assign_group_id"):
            query_result = query_result.exclude(id=self.initial_data["assign_group_id"])
        if query_result.exists():
            raise ValidationError(detail=_("当前业务下已经存在优先级别为({})的分派规则组，请重新确认").format(value))
        return value

    def validate_name(self, value):
        """
        分派名称校验，同一个业务下的优先级别需要唯一
        """
        if value.startswith("集成内置") or value.startswith("Datalink BuiltIn"):
            raise ValidationError(detail="Name starts with 'Datalink BuiltIn' and '集成内置' is forbidden")

        query_result = AlertAssignGroup.objects.filter(
            name=value, bk_biz_id__in=[self.initial_data["bk_biz_id"], GLOBAL_BIZ_ID]
        )
        if self.initial_data.get("assign_group_id"):
            query_result = query_result.exclude(id=self.initial_data["assign_group_id"])
        if query_result.exists():
            raise ValidationError(detail=_("当前业务下已经存在名称为({})的分派规则组，请重新确认").format(value))
        return value

    def validate_rules(self, value):
        for rule in value:
            for action in rule.get("actions", []):
                if action["action_type"] != ActionPluginType.NOTICE:
                    continue
                if not action.get("upgrade_config", {}).get("is_enabled"):
                    continue
                if set(action["upgrade_config"]["user_groups"]) & set(rule.get("user_groups", [])):
                    raise ValidationError(detail=_("通知升级的用户组不能包含第一次接收告警的用户组"))
        return value

    @staticmethod
    def normalize_rules(rules, group_id, *, bk_biz_id=None, lock=False):
        # 只需为省略旧/新动作字段的已有规则取回配置。按组批量读取，避免逐行查询。
        rule_ids = [
            rule["id"] for rule in rules if rule.get("id") and ("dispatch_config" not in rule or "actions" not in rule)
        ]
        queryset = AlertAssignRule.objects.filter(assign_group_id=group_id, id__in=rule_ids)
        if bk_biz_id is not None:
            queryset = queryset.filter(bk_biz_id=bk_biz_id)
        if lock:
            queryset = queryset.order_by("id").select_for_update()
        existing_actions = dict(queryset.values_list("id", "actions")) if rule_ids else {}
        return [normalize_rule_actions(rule, existing_actions.get(rule.get("id"), ())) for rule in rules]

    def validate(self, attrs):
        return {
            **attrs,
            "rules": self.normalize_rules(
                attrs["rules"], attrs.get("assign_group_id"), bk_biz_id=attrs.get("bk_biz_id")
            ),
        }


class BatchSaveAssignRulesSlz(BatchAssignRulesSlz):
    priority = serializers.IntegerField(label="优先级", required=True)
    name = serializers.CharField(label="规则组名称", required=True)

    def validate_group_name(self, value):
        return self.validate_name(value)

    def validate_assign_group_id(self, value):
        if value and AlertAssignGroup.objects.filter(id=value, source=DATALINK_SOURCE).exists():
            raise ValidationError(detail="Edit datalink builtin rules is forbidden")
        return value

    def validate(self, attrs):
        group_id = attrs.get("assign_group_id")
        if group_id and not AlertAssignGroup.objects.filter(id=group_id, bk_biz_id=attrs["bk_biz_id"]).exists():
            raise ValidationError(detail="Assign group does not exist in target business")
        requested_rule_ids = {rule["id"] for rule in attrs.get("rules", []) if rule.get("id")}
        if requested_rule_ids:
            if not group_id:
                raise ValidationError(detail="Assign rule id is not allowed when creating a new assign group")
            matched_rule_ids = set(
                AlertAssignRule.objects.filter(
                    assign_group_id=group_id, bk_biz_id=attrs["bk_biz_id"], id__in=requested_rule_ids
                ).values_list("id", flat=True)
            )
            missing_rule_ids = sorted(requested_rule_ids - matched_rule_ids)
            if missing_rule_ids:
                raise ValidationError(
                    detail=f"Assign rule(s) {missing_rule_ids} do not exist in target assign group({group_id})"
                )
        # 保留哪些字段由客户端显式提交，写入时用最新的规则配置再次合并。
        super().validate(attrs)
        return attrs

    @staticmethod
    def save_rules(group, rules):
        normalized_rules = BatchAssignRulesSlz.normalize_rules(rules, group.id, bk_biz_id=group.bk_biz_id, lock=True)
        requested_rule_ids = {rule["id"] for rule in normalized_rules if rule.get("id")}
        if requested_rule_ids:
            matched_rule_ids = set(
                AlertAssignRule.objects.filter(
                    assign_group_id=group.id, bk_biz_id=group.bk_biz_id, id__in=sorted(requested_rule_ids)
                )
                .order_by("id")
                .select_for_update()
                .values_list("id", flat=True)
            )
            missing_rule_ids = sorted(requested_rule_ids - matched_rule_ids)
            if missing_rule_ids:
                raise ValidationError(
                    detail=f"Assign rule(s) {missing_rule_ids} do not exist in target assign group({group.id})"
                )

        new_rules = []
        existed_rules = []
        for rule in normalized_rules:
            rule_id = rule.pop("id", None)
            rule["assign_group_id"] = group.id
            rule["bk_biz_id"] = group.bk_biz_id
            if rule_id:
                updated = AlertAssignRule.objects.filter(
                    id=rule_id, assign_group_id=group.id, bk_biz_id=group.bk_biz_id
                ).update(**rule)
                if not updated:
                    raise ValidationError(
                        detail=f"Assign rule({rule_id}) does not exist in target assign group({group.id})"
                    )
                existed_rules.append(rule_id)
                continue
            new_rules.append(AlertAssignRule(**rule))
        group_rules = AlertAssignRule.objects.filter(assign_group_id=group.id, bk_biz_id=group.bk_biz_id)
        aborted_rules = list(group_rules.exclude(id__in=existed_rules).values_list("id", flat=True))
        if aborted_rules:
            group_rules.filter(id__in=aborted_rules).delete()
        AlertAssignRule.objects.bulk_create(new_rules)
        return {
            "bk_biz_id": group.bk_biz_id,
            "assign_group_id": group.id,
            "rules": list(group_rules.values_list("id", flat=True)),
            "aborted_rules": aborted_rules,
        }

    @staticmethod
    def save(validated_data):
        """
        保存分派告警组和规则
        """
        with transaction.atomic(using=router.db_for_write(AlertAssignGroup)):
            group_id = validated_data.get("assign_group_id")
            rules = validated_data["rules"]
            requested_rule_ids = {rule["id"] for rule in rules if rule.get("id")}
            if group_id:
                group = AlertAssignGroup.objects.select_for_update().get(
                    id=group_id, bk_biz_id=validated_data["bk_biz_id"]
                )
                if requested_rule_ids:
                    matched_rule_ids = set(
                        AlertAssignRule.objects.filter(
                            assign_group_id=group.id, bk_biz_id=group.bk_biz_id, id__in=sorted(requested_rule_ids)
                        )
                        .order_by("id")
                        .select_for_update()
                        .values_list("id", flat=True)
                    )
                    missing_rule_ids = sorted(requested_rule_ids - matched_rule_ids)
                    if missing_rule_ids:
                        raise ValidationError(
                            detail=f"Assign rule(s) {missing_rule_ids} do not exist in target assign group({group.id})"
                        )
                group.name = validated_data["name"]
                group.priority = validated_data["priority"]
                group.hash = ""
                group.snippet = ""
                group.save()
            else:
                if requested_rule_ids:
                    raise ValidationError(detail="Assign rule id is not allowed when creating a new assign group")
                group = AlertAssignGroup.objects.create(
                    name=validated_data["name"],
                    priority=validated_data["priority"],
                    bk_biz_id=validated_data["bk_biz_id"],
                )
            return BatchSaveAssignRulesSlz.save_rules(group, rules)

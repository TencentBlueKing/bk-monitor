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

from bkmonitor.action.assign_compat import AI_NOISE_GUARD, decode_ai_noise_rule, encode_ai_noise_rule
from bkmonitor.models import AlertAssignGroup, AlertAssignRule
from constants.action import GLOBAL_BIZ_ID, ActionPluginType, AssignActionType, NoiseScope, UserGroupType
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
        if cleaned_value == AI_NOISE_GUARD["field"]:
            raise ValidationError(_("规则包含内部兼容字段，请使用新版接口重新读取"))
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


class ChatIDsField(serializers.ListField):
    child = serializers.CharField()

    def to_internal_value(self, data):
        if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
            raise ValidationError(_("群 ID 必须为字符串列表"))
        return list(dict.fromkeys(super().to_internal_value(data)))


class AIAnalysisSerializer(serializers.Serializer):
    # 旧用户组配置只接受原样回存，必须在拿到原规则后再校验。
    user_groups = serializers.ListField(
        label="分析结果通知组", child=serializers.IntegerField(min_value=1), required=False
    )
    alert_chat_ids = ChatIDsField(label="告警分析群", allow_empty=False, required=False)
    incident_chat_ids = ChatIDsField(label="故障分析群", allow_empty=False, required=False)

    def validate(self, attrs):
        if "alert_chat_ids" in attrs or "incident_chat_ids" in attrs:
            if "user_groups" in attrs or not (attrs.get("alert_chat_ids") and attrs.get("incident_chat_ids")):
                raise ValidationError(_("请同时配置告警分析群和故障分析群，不能混用告警组"))
        return attrs


class DispatchConfigSerializer(serializers.Serializer):
    ai_analysis = AIAnalysisSerializer(label="AI 分析", allow_null=True, default=None)
    noise = serializers.BooleanField(label="标记为噪声", default=False)
    noise_scopes = serializers.ListField(
        label="降噪方向", child=serializers.ChoiceField(choices=NoiseScope.ALL), allow_empty=False, required=False
    )
    noise_remark = serializers.CharField(label="噪声规则备注", required=False, allow_blank=True)

    def validate(self, attrs):
        if "noise_scopes" in attrs and not attrs.get("noise"):
            raise ValidationError(_("请先开启标记为噪声"))
        return attrs


def split_dispatch_actions(actions):
    ordinary = []
    dispatch = {"ai_analysis": None, "noise": False}
    for action in actions:
        action_type = action["action_type"]
        if action_type == AssignActionType.AI_ANALYSIS:
            if action.get("is_enabled"):
                dispatch["ai_analysis"] = {
                    key: action[key] for key in ("user_groups", "alert_chat_ids", "incident_chat_ids") if key in action
                }
        elif action_type == AssignActionType.NOISE:
            dispatch["noise"] = bool(action.get("is_enabled"))
            if dispatch["noise"]:
                dispatch["noise_scopes"] = list(action.get("noise_scopes", NoiseScope.ALL))
            if dispatch["noise"] and action.get("remark"):
                dispatch["noise_remark"] = action["remark"]
        else:
            ordinary.append(action)
    return ordinary, dispatch


def normalize_rule_actions(rule, existing_actions=(), existing_user_groups=()):
    """合并客户端显式提交的配置与已存规则，生成缓存和匹配器共用的 actions。"""
    rule = rule.copy()
    ordinary, existing = split_dispatch_actions(existing_actions)
    if "actions" in rule:
        # PATCH 会跳过嵌套字段的默认值，但替换整个动作列表时其启用默认值仍为 True。
        ordinary = [{"is_enabled": True, **action} for action in rule["actions"]]
    dispatch = rule.pop("dispatch_config", existing)
    ai_analysis = dispatch.get("ai_analysis")
    if ai_analysis is not None and "alert_chat_ids" not in ai_analysis and ai_analysis != existing["ai_analysis"]:
        raise ValidationError({"dispatch_config": _("请同时配置告警分析群和故障分析群")})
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
        # 老表单省略方向时保留原选择，防止单向被扩大成双向。
        scopes = dispatch.get("noise_scopes", existing.get("noise_scopes", NoiseScope.ALL))
        noise_action = {
            "action_type": AssignActionType.NOISE,
            "is_enabled": True,
            "noise_scopes": [scope for scope in NoiseScope.ALL if scope in scopes],
        }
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
        self._normalize_update(self.instance, attrs)
        return attrs

    @staticmethod
    def _normalize_update(instance, attrs):
        # PATCH 可以只切换方向或只修改条件，两者须基于同一份原规则重新编码。
        current = decode_ai_noise_rule({"actions": instance.actions, "conditions": instance.conditions})
        return normalize_rule_actions(
            {"conditions": current["conditions"], **attrs}, current["actions"], instance.user_groups
        )

    def create(self, validated_data):
        return super().create(encode_ai_noise_rule(validated_data))

    def update(self, instance, validated_data):
        # 旧客户端只更新普通动作，在持锁的最新配置上合并，保留同时提交的扩展配置。
        with transaction.atomic(using=router.db_for_write(AlertAssignRule)):
            instance = AlertAssignRule.objects.select_for_update().get(pk=instance.pk)
            return super().update(instance, encode_ai_noise_rule(self._normalize_update(instance, validated_data)))

    def to_representation(self, instance):
        data = decode_ai_noise_rule(super().to_representation(instance))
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
        data["dispatch_config_version"] = 2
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
        # 即使表单提交了全部字段，兼容旧 AI 和单向降噪时也要与同业务同组的原值核对。
        rule_ids = [rule["id"] for rule in rules if rule.get("id")]
        queryset = AlertAssignRule.objects.filter(assign_group_id=group_id, id__in=rule_ids)
        if bk_biz_id is not None:
            queryset = queryset.filter(bk_biz_id=bk_biz_id)
        if lock:
            queryset = queryset.select_for_update()
        existing_actions = (
            {row["id"]: decode_ai_noise_rule(row)["actions"] for row in queryset.values("id", "actions", "conditions")}
            if rule_ids
            else {}
        )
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
        # 保留哪些字段由客户端显式提交，写入时用最新的规则配置再次合并。
        super().validate(attrs)
        return attrs

    @staticmethod
    def save_rules(group, rules):
        new_rules = []
        existed_rules = []
        for rule in BatchAssignRulesSlz.normalize_rules(rules, group.id, bk_biz_id=group.bk_biz_id, lock=True):
            rule = encode_ai_noise_rule(rule)
            rule_id = rule.pop("id", None)
            rule["assign_group_id"] = group.id
            rule["bk_biz_id"] = group.bk_biz_id
            if rule_id:
                existed_rules.append(rule_id)
                AlertAssignRule.objects.filter(id=rule_id, assign_group_id=group.id, bk_biz_id=group.bk_biz_id).update(
                    **rule
                )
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
            if group_id:
                group = AlertAssignGroup.objects.select_for_update().get(
                    id=group_id, bk_biz_id=validated_data["bk_biz_id"]
                )
                group.name = validated_data["name"]
                group.priority = validated_data["priority"]
                group.hash = ""
                group.snippet = ""
                group.save()
            else:
                group = AlertAssignGroup.objects.create(
                    name=validated_data["name"],
                    priority=validated_data["priority"],
                    bk_biz_id=validated_data["bk_biz_id"],
                )
            return BatchSaveAssignRulesSlz.save_rules(group, validated_data["rules"])

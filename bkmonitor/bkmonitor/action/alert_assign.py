"""
Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
Copyright (C) 2017-2025 Tencent. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""

import json
import logging
import time
from collections import defaultdict
from functools import cached_property

from django.utils.translation import gettext as _

from bkmonitor.documents import AlertDocument, AlertLog
from bkmonitor.utils.common_utils import count_md5
from bkmonitor.utils.range import load_condition_instance
from constants.action import ActionPluginType, AssignActionType, AssignMode, NoiseScope, UserGroupType
from constants.alert import AI_ANALYZE_TAG, AI_SUPPRESSED_TAG, DISPATCH_SUPPRESSED_TAG, EVENT_SEVERITY_DICT, NOISE_TAG
from core.drf_resource import api

logger = logging.getLogger("fta_action.run")

LEGACY_ACTION_TYPES = {ActionPluginType.NOTICE, ActionPluginType.ITSM}
ORDINARY_ACTION_TYPES = LEGACY_ACTION_TYPES | {AssignActionType.AI_ANALYSIS}
ACTION_SCOPES = {
    ActionPluginType.NOTICE: NoiseScope.DISPATCH,
    ActionPluginType.ITSM: NoiseScope.DISPATCH,
    AssignActionType.AI_ANALYSIS: NoiseScope.AI,
}


class UpgradeRuleMatch:
    """
    升级适配
    """

    def __init__(self, upgrade_config):
        self.upgrade_config = upgrade_config
        self.is_upgrade = False

    @property
    def is_upgrade_enable(self):
        return self.upgrade_config.get("is_enabled", False)

    def need_upgrade(self, notice_interval, last_group_index=None):
        # 判断是否已经达到了升级的条件
        if not self.is_upgrade_enable:
            # 不需要升级的或者告警为空，直接返回False
            return False
        upgrade_interval = self.upgrade_config.get("upgrade_interval", 0) * 60
        if upgrade_interval <= notice_interval:
            # 时间间隔满足了之后, 判断是否已经全部通知完
            _, group_index = self.get_upgrade_user_group(last_group_index)
            return group_index != last_group_index
        return False

    def get_upgrade_user_group(self, last_group_index=None, need_upgrade=True):
        """
        获取时间间隔已经满足的情况下是否还有关注人未通知
        :param last_group_index: 上一次的通知记录
        :param need_upgrade: 是否满足间隔条件
        :return:
        """
        upgrade_user_groups = self.upgrade_config.get("user_groups", [])
        if last_group_index is None and need_upgrade:
            # 第一次升级，返回第一组
            self.is_upgrade = True
            return [upgrade_user_groups[0]], 0
        if need_upgrade and last_group_index + 1 < len(upgrade_user_groups):
            # 如果升级之后再次超过升级事件，且存在下一个告警组， 则直接通知下一组成员
            self.is_upgrade = True
            group_index = last_group_index + 1
            return [upgrade_user_groups[group_index]], group_index
        return [], last_group_index


def rule_additional_tags(rule):
    """分派规则可参与属性裁决的标签，不包含系统维护的降噪标记。"""
    reserved = {NOISE_TAG, DISPATCH_SUPPRESSED_TAG, AI_SUPPRESSED_TAG}
    return [tag for tag in rule.get("additional_tags", []) if tag["key"] not in reserved]


class AssignRuleMatch:
    """分派规则适配"""

    def __init__(self, assign_rule, assign_rule_snap=None, alert: AlertDocument = None, *, condition_cache=None):
        """
        :param assign_rule:  规则ID
        :param assign_rule_snap:
        :return:
        """
        self.assign_rule = assign_rule
        self.assign_rule_snap = dict(assign_rule_snap or {})
        self.alert = alert
        self.condition_cache = condition_cache
        self.matched_types = set()
        self.matched_noise_scopes = set()
        self.apply_attributes = False

    @cached_property
    def dimension_check(self):
        if self.condition_cache is None:
            return self.build_dimension_check()
        # 后台批次缓存持有原规则；草稿和动态分组预览按本次输入编译。
        key = id(self.assign_rule)
        if key not in self.condition_cache:
            self.condition_cache[key] = self.build_dimension_check()
        return self.condition_cache[key]

    def build_dimension_check(self):
        or_cond = []
        and_cond = []
        for condition in self.assign_rule["conditions"]:
            if condition.get("condition") == "or" and and_cond:
                or_cond.append(and_cond)
                and_cond = []
            and_cond.append(condition)
        if and_cond:
            or_cond.append(and_cond)
        return load_condition_instance(or_cond, False, cache_eq_values=self.condition_cache is not None)

    def assign_group(self):
        return {
            "group_id": self.assign_rule["assign_group_id"],
            "group_name": self.assign_rule.get("group_name", self.assign_rule.get("name", "")),
        }

    def snapshot(self, *, history_only=False):
        snapshot = {key: value for key, value in self.assign_rule.items() if key not in ("alerts", "suppressed_alerts")}
        if history_only:
            # 被压制的规则仅用于展示配置，无需复制动态组展开后的主机全集。
            if "configured_conditions" in snapshot:
                snapshot.pop("conditions")
        else:
            # 当前配置与同一生效规则的升级进度一起保存，供后续通知使用。
            for field in ("last_group_index", "last_upgrade_time"):
                if field in self.assign_rule_snap:
                    snapshot[field] = self.assign_rule_snap[field]
        return snapshot

    @property
    def rule_id(self):
        return self.assign_rule.get("id")

    @property
    def snap_rule_id(self):
        if self.assign_rule_snap:
            return self.assign_rule_snap.get("id")

    @property
    def is_changed(self):
        # 判断当前的分派规则是否已经发生了变化
        if self.is_new:
            return True
        # 比较分派的用户组和分派条件
        new_rule_md5 = count_md5(
            {
                "user_groups": self.assign_rule.get("user_groups", []),
                "conditions": self.assign_rule["conditions"],
            }
        )
        snap_rule_md5 = count_md5(
            {
                "user_groups": self.assign_rule_snap.get("user_groups", []),
                "conditions": self.assign_rule_snap["conditions"],
            }
        )
        return new_rule_md5 != snap_rule_md5

    @property
    def is_new(self):
        """
        是否为新增
        """
        if self.snap_rule_id is None:
            return True
        return self.snap_rule_id and self.rule_id and self.snap_rule_id != self.rule_id

    def is_matched(self, dimensions):
        """
        当前规则是否适配
        :param dimensions: 告警维度信息
        :return:
        """
        if self.is_changed:
            # 如果为新或者发生了变化，需要重新适配
            return self.dimension_check.is_match(dimensions)
        return True

    @property
    def user_groups(self):
        if not self.notice_action:
            # 如果没有通知配置，直接返回
            return []
        return self.assign_rule.get("user_groups", [])

    @cached_property
    def actions(self):
        actions = {}
        for action in self.assign_rule.get("actions", []):
            kind = action["action_type"]
            if kind not in ORDINARY_ACTION_TYPES and kind != AssignActionType.NOISE:
                continue
            # 历史 ITSM 配置只存 action_id，没有 is_enabled。
            if not action.get("is_enabled", kind == ActionPluginType.ITSM):
                continue
            if kind == ActionPluginType.ITSM and not action.get("action_id"):
                continue
            actions.setdefault(kind, action)
        return actions

    @cached_property
    def noise_scopes(self):
        noise = self.actions.get(AssignActionType.NOISE)
        return set(noise.get("noise_scopes", NoiseScope.ALL)) if noise else set()

    @property
    def notice_action(self):
        return self.actions.get(ActionPluginType.NOTICE, {})

    @property
    def itsm_action(self):
        return self.actions.get(ActionPluginType.ITSM)

    def uses_legacy_tier(self, *, noise_won=False):
        # 旧空动作规则命中后仍接管默认通知。仅 AI 的规则不占用旧分派层。
        return bool(
            self.actions.keys() & LEGACY_ACTION_TYPES
            or self.alert_severity
            or self.additional_tags
            or (not self.actions and not noise_won)
        )

    @property
    def overrides_notice(self):
        return bool(self.matched_types & LEGACY_ACTION_TYPES or (self.apply_attributes and not self.actions))

    @property
    def upgrade_rule(self):
        return UpgradeRuleMatch(self.notice_action.get("upgrade_config", {}))

    @property
    def additional_tags(self):
        return rule_additional_tags(self.assign_rule)

    @property
    def alert_severity(self):
        return self.assign_rule.get("alert_severity", 0)

    @property
    def alert_duration(self):
        if self.alert:
            return self.alert.duration
        return 0

    @property
    def need_upgrade(self):
        current_time = int(time.time())

        last_upgrade_time = self.assign_rule_snap.get("last_upgrade_time", current_time)
        last_group_index = self.assign_rule_snap.get("last_group_index")
        latest_upgrade_interval = current_time - last_upgrade_time
        return self.upgrade_rule.need_upgrade(latest_upgrade_interval or self.alert_duration, last_group_index)

    def get_upgrade_user_group(self):
        """
        获取升级告警通知组
        :return:n
        """

        if not self.need_upgrade:
            # 不需要升级的情况下且从来没有过升级通知, 直接返回空
            return []

        last_group_index = self.assign_rule_snap.get("last_group_index")
        notice_groups, current_group_index = self.upgrade_rule.get_upgrade_user_group(
            last_group_index, self.need_upgrade
        )
        if last_group_index == current_group_index:
            # 如果已经完全升级通知了，则表示全部知会给升级负责人
            return []
        self.assign_rule_snap["last_group_index"] = current_group_index
        self.assign_rule_snap["last_upgrade_time"] = int(time.time())
        logger.info(
            "alert(%s) upgraded by rule(%s), current group index(%s), last_group_index(%s), last_upgrade_time(%s)",
            self.alert.id,
            self.assign_rule["id"],
            current_group_index,
            self.assign_rule_snap.get("last_group_index"),
            self.assign_rule_snap.get("last_upgrade_time"),
        )
        return notice_groups

    def notice_user_groups(self):
        """
        告警负责人
        """
        if not self.notice_action:
            # 没有通知事件，忽略
            return []
        return self.user_groups

    @property
    def user_type(self):
        """
        告警关注人
        """
        return self.assign_rule.get("user_type", UserGroupType.MAIN)


class AlertMatchContext:
    """告警条件匹配上下文，不包含分派规则或分派结果。"""

    def __init__(self, alert: AlertDocument, notice_users=None, cmdb_attrs=None):
        self.alert = alert
        self.origin_severity = alert.severity
        self.notice_users = notice_users or []
        self.bk_biz_id = self.alert.event.bk_biz_id
        self.cmdb_dimensions = self.get_match_cmdb_dimensions(cmdb_attrs)
        self.dimensions = self.get_match_dimensions()

    def get_match_cmdb_dimensions(self, cmdb_attrs):
        """
        获取CMDB相关的维度信息
        """
        if not cmdb_attrs:
            return {}
        host = cmdb_attrs["host"]
        if not host:
            # 如果不存在主机，也不会存在拓扑信息，直接返回
            return {}
        cmdb_dimensions = defaultdict(list)
        for attr_key, attr_value in host.get_attrs().items():
            cmdb_dimensions[f"host.{attr_key}"].append(attr_value)
        for biz_set in cmdb_attrs["sets"]:
            if not biz_set:
                # 如果当前缓存获取的信息不正确，忽略属性，避免直接报错
                continue
            for attr_key, attr_value in biz_set.get_attrs().items():
                cmdb_dimensions[f"set.{attr_key}"].append(attr_value)
        for biz_module in cmdb_attrs["modules"]:
            if not biz_module:
                continue
            for attr_key, attr_value in biz_module.get_attrs().items():
                cmdb_dimensions[f"module.{attr_key}"].append(attr_value)
        return cmdb_dimensions

    def get_match_dimensions(self):
        """
        获取当前告警的维度
        :return:
        """
        # 第一部分： 告警的属性字段
        dimensions = {
            "alert.event_source": getattr(self.alert.event, "plugin_id", None),
            "alert.scenario": self.alert.strategy["scenario"] if self.alert.strategy else "",
            "alert.strategy_id": str(self.alert.strategy["id"]) if self.alert.strategy else "",
            "alert.name": self.alert.alert_name,
            "alert.metric": [m for m in self.alert.event.metric],
            "alert.labels": list(getattr(self.alert, "labels", [])),
            "labels": list(getattr(self.alert, "labels", [])),
            "is_empty_users": "true" if not self.notice_users else "false",
            "notice_users": self.notice_users,
            "ip": getattr(self.alert.event, "ip", None),
            "bk_cloud_id": str(self.alert.event.bk_cloud_id) if hasattr(self.alert.event, "bk_cloud_id") else None,
            # 新增bk_host_id 用以匹配动态分组
            "bk_host_id": str(self.alert.event.bk_host_id) if hasattr(self.alert.event, "bk_host_id") else None,
        }
        # 第二部分： 告警维度
        alert_dimensions = [d.to_dict() for d in self.alert.dimensions]
        dimensions.update(
            {d["key"][5:] if d["key"].startswith("tags.") else d["key"]: d.get("value", "") for d in alert_dimensions}
        )
        origin_alarm_dimensions = self.alert.origin_alarm["data"]["dimensions"] if self.alert.origin_alarm else {}
        dimensions.update(origin_alarm_dimensions)

        # 第三部分： 第三方接入告警，直接使用tags内容
        alert_tags = [d.to_dict() for d in self.alert.event.tags]
        dimensions.update({f"tags.{d['key']}": d.get("value", "") for d in alert_tags})

        # 第四部分： cmdb相关的节点属性
        dimensions.update(self.cmdb_dimensions)

        return dimensions

    def get_host_ids_by_dynamic_groups(self, dynamic_group_ids):
        host_ids = set()
        dynamic_group_hosts = api.cmdb.batch_execute_dynamic_group(
            bk_biz_id=self.bk_biz_id, ids=dynamic_group_ids, bk_obj_id="host"
        )
        for dynamic_group_host in dynamic_group_hosts.values():
            for host in dynamic_group_host:
                host_ids.add(host.bk_host_id)

        return list(host_ids)


class AlertAssignMatchManager(AlertMatchContext):
    """
    告警分派管理
    """

    required_action_types = ORDINARY_ACTION_TYPES
    required_noise_scopes = set(NoiseScope.ALL)

    def __init__(
        self,
        alert: AlertDocument,
        notice_users=None,
        group_rules: list = None,
        assign_mode=None,
        notice_type=None,
        cmdb_attrs=None,
        explain=False,
        dynamic_group_hosts=None,
    ):
        """
        :param alert: 告警
        :param notice_users: 通知人员
        :param group_rules: 指定的分派规则, 以优先级
        """
        super().__init__(alert, notice_users=notice_users, cmdb_attrs=cmdb_attrs)
        # 仅通知情况下
        self.origin_notice_users_object = None
        # 针对存量的数据，默认为通知+分派规则
        self.assign_mode = assign_mode or [AssignMode.ONLY_NOTICE, AssignMode.BY_RULE]
        self.notice_type = notice_type
        extra_info = self.alert.extra_info.to_dict() if self.alert.extra_info else {}
        self.rule_snaps = extra_info.get("rule_snaps") or {}
        self.group_rules = group_rules or []
        self.explain = explain
        self.notification_pass = False
        self.dynamic_group_hosts = dynamic_group_hosts if dynamic_group_hosts is not None else {}
        self.matched_rules: list[AssignRuleMatch] = []
        self.matched_rule_info = {
            "notice_upgrade_user_groups": [],
            "follow_groups": [],
            "notice_appointees": [],
            "itsm_actions": {},
            "severity": 0,
            "additional_tags": [],
            "rule_snaps": {},
            "group_info": {},
            "dispatch_result": {"ai_analysis": None, "noise": False},
            "matched_rules": [],
        }
        self.severity_source = ""

    def iter_priority_rules(self):
        """调试使用调用方排好序的规则，后台按需从缓存取下一层。"""
        for rules in self.group_rules:
            if rules:
                yield rules[0].get("priority"), rules

    def make_rule_match(self, rule):
        return AssignRuleMatch(rule, self.rule_snaps.get(str(rule.get("id"))), self.alert)

    def resolve_conditions(self, rule):
        if not any(condition["field"] == "dynamic_group" for condition in rule["conditions"]):
            return rule
        conditions = []
        for condition in rule["conditions"]:
            if condition["field"] == "dynamic_group":
                group_ids = tuple(condition["value"])
                if group_ids not in self.dynamic_group_hosts:
                    self.dynamic_group_hosts[group_ids] = self.get_host_ids_by_dynamic_groups(list(group_ids))
                condition = {**condition, "value": self.dynamic_group_hosts[group_ids], "field": "bk_host_id"}
            conditions.append(condition)
        return {**rule, "conditions": conditions, "configured_conditions": rule["conditions"]}

    def get_matched_rules(self, *, record_history=False) -> list[AssignRuleMatch]:
        matched_rules = []
        self.matched_rule_info["matched_rules"] = []
        self.matched_rule_info["rule_snaps"] = {}
        if AssignMode.BY_RULE not in self.assign_mode and not (record_history or self.explain):
            return matched_rules
        if record_history:
            self.matched_rule_info["history_complete"] = True
        explain = record_history or self.explain
        settled = False
        try:
            for rules, settled in self._match_priority_tiers(explain, record_history):
                matched_rules.extend(rules)
                if settled and not explain:
                    break
        except Exception:
            # 已裁决的动作不依赖后续层。补充历史失败时直接保留结果，避免重新取缓存。
            if not (settled and record_history):
                raise
            self._mark_history_incomplete()
        return matched_rules

    def _mark_history_incomplete(self):
        self.matched_rule_info["history_complete"] = False
        logger.exception("alert(%s) failed to collect full dispatch history", self.alert.id)

    def _match_priority_tiers(self, explain, record_history):
        dispatch = AssignMode.BY_RULE in self.assign_mode
        eligible = ORDINARY_ACTION_TYPES if dispatch else {AssignActionType.AI_ANALYSIS}
        scopes = set(NoiseScope.ALL) if dispatch else {NoiseScope.AI}
        if self.notification_pass:
            # 后续通知只重算普通动作，AI 和降噪已在建档时冻结。
            eligible = LEGACY_ACTION_TYPES
            scopes.clear()
        resolved = set()
        blocked = set()
        attributes_resolved = not dispatch
        noise = AssignActionType.NOISE
        # 同一组可能有多条命中规则。时间只属于本次建档，不能写回批次共享的规则缓存。
        group_matched_at = {}
        for priority, rules in self.iter_priority_rules():
            decided = blocked | {ACTION_SCOPES[kind] for kind in resolved}
            remaining = {kind for kind in eligible - resolved if ACTION_SCOPES[kind] not in blocked}
            hits = []
            for rule in rules:
                if not rule.get("is_enabled"):
                    continue
                match = self.make_rule_match(rule)
                directions = match.noise_scopes & scopes
                # 通知重算时，带级别或标签的规则仍占用原属性层，避免低层空动作接管策略通知。
                if match.noise_scopes and not directions and not self.notification_pass:
                    continue
                if not dispatch and not (directions or eligible & match.actions.keys()):
                    continue
                needed = (
                    remaining & match.actions.keys()
                    or directions - decided
                    or (not attributes_resolved and match.uses_legacy_tier())
                )
                if not (needed or explain):
                    continue
                try:
                    match.assign_rule = self.resolve_conditions(rule)
                    if match.is_matched(self.dimensions):
                        if record_history:
                            group_id = match.assign_rule["assign_group_id"]
                            if group_id not in group_matched_at:
                                group_matched_at[group_id] = int(time.time())
                        hits.append(match)
                except Exception:
                    if needed or not record_history:
                        raise
                    # 本条规则已被压制，其他层仍可能有尚未裁决的动作。
                    self._mark_history_incomplete()

            # 同层正向动作优先。放行一个方向后，该方向的另一个动作仍可在低层胜出。
            winners = remaining & {kind for hit in hits for kind in hit.actions}
            allowed = {ACTION_SCOPES[kind] for kind in winners}
            suppressed_scopes = ({scope for hit in hits for scope in hit.noise_scopes} & scopes) - decided - allowed

            matched_rules = []
            for hit in hits:
                hit.matched_types = hit.actions.keys() & winners
                hit.matched_noise_scopes = hit.noise_scopes & suppressed_scopes
                if hit.matched_noise_scopes:
                    hit.matched_types.add(noise)
                hit.apply_attributes = not attributes_resolved and hit.uses_legacy_tier(
                    noise_won=NoiseScope.DISPATCH in suppressed_scopes
                )
                if hit.matched_types or (hit.apply_attributes and (not self.notification_pass or not hit.actions)):
                    matched_rules.append(hit)
                elif record_history:
                    self.matched_rule_info["rule_snaps"][str(hit.rule_id)] = hit.snapshot(history_only=True)
                decision = self._explain_match(hit, priority, eligible, scopes, blocked, decided)
                if record_history:
                    decision["matched_at"] = group_matched_at[decision["group_id"]]
                    # 等级和标签按独立的层级选择，不能从通知动作是否胜出推断。
                    if hit.alert_severity or hit.additional_tags:
                        decision["attributes_selected"] = hit.apply_attributes
                self.matched_rule_info["matched_rules"].append(decision)

            resolved.update(winners)
            blocked.update(suppressed_scopes)
            attributes_resolved |= NoiseScope.DISPATCH in blocked or any(hit.apply_attributes for hit in hits)
            required = eligible if explain else self.required_action_types & eligible
            finished = resolved | {kind for kind in eligible if ACTION_SCOPES[kind] in blocked}
            checked_scopes = decided | allowed | suppressed_scopes
            yield (
                matched_rules,
                (
                    attributes_resolved
                    and required <= finished
                    and self.required_noise_scopes & scopes <= checked_scopes
                ),
            )

    def _explain_match(self, hit, priority, eligible, scopes, blocked, decided):
        suppressed = {}
        for kind in hit.actions.keys() - hit.matched_types - {AssignActionType.NOISE}:
            if kind not in eligible:
                if not self.notification_pass:
                    suppressed[kind] = "strategy_only_notice"
            elif ACTION_SCOPES[kind] in blocked:
                suppressed[kind] = "noise_won"
            else:
                suppressed[kind] = "higher_priority_same_type"
        decision = {
            "rule_id": hit.rule_id,
            **hit.assign_group(),
            "priority": priority,
            "action_types": sorted(hit.matched_types),
            "suppressed_actions": suppressed,
        }
        if hit.noise_scopes:
            reasons = {}
            for scope in NoiseScope.ALL:
                if scope not in hit.noise_scopes or scope in hit.matched_noise_scopes:
                    continue
                if scope not in scopes:
                    reasons[scope] = "strategy_only_notice"
                elif scope in blocked:
                    reasons[scope] = "higher_priority_same_type"
                elif scope in decided:
                    reasons[scope] = "higher_priority_ordinary"
                else:
                    reasons[scope] = "ordinary_at_same_priority"
            decision["noise_scopes"] = [scope for scope in NoiseScope.ALL if scope in hit.matched_noise_scopes]
            decision["suppressed_noise_scopes"] = reasons
            if not hit.matched_noise_scopes:
                suppressed[AssignActionType.NOISE] = next(iter(reasons.values()))
        return decision

    def get_itsm_actions(self):
        """
        获取流程的规则对应的通知组
        """
        return self.matched_rule_info["itsm_actions"]

    def get_notice_user_groups(self):
        """
        获取适配的规则对应的通知组
        """
        return set(self.matched_rule_info["notice_appointees"]) | set(self.matched_rule_info["follow_groups"])

    @property
    def severity(self):
        return self.matched_rule_info["severity"]

    @property
    def additional_tags(self):
        return self.matched_rule_info["additional_tags"]

    @property
    def new_rule_snaps(self):
        return self.matched_rule_info["rule_snaps"]

    @property
    def matched_group_info(self):
        return self.matched_rule_info["group_info"]

    def get_matched_rule_info(self):
        if not self.matched_rules:
            return
        notice_user_groups = []
        follow_groups = []
        itsm_user_groups = defaultdict(list)
        all_severity = []
        additional_tags = []
        new_rule_snaps = {}
        ai_groups = defaultdict(list)
        noise_rule = None
        noise_scopes = set()
        # 已建档的通知、升级和重试沿用原级别与标签。缺少建档快照的存量告警仍由首次分派补齐。
        frozen_attributes = self.notification_pass and "matched_rule_info" in self.alert.extra_info
        for rule_obj in self.matched_rules:
            if rule_obj.apply_attributes and not frozen_attributes:
                additional_tags.extend(rule_obj.additional_tags)
                all_severity.append(rule_obj.alert_severity or self.alert.severity)
                if rule_obj.alert_severity:
                    self.severity_source = AssignMode.BY_RULE
            if ActionPluginType.NOTICE in rule_obj.matched_types:
                groups = rule_obj.get_upgrade_user_group() if self.notice_type == "upgrade" else rule_obj.user_groups
                receivers = follow_groups if rule_obj.user_type == UserGroupType.FOLLOWER else notice_user_groups
                receivers.extend(groups)
            if ActionPluginType.ITSM in rule_obj.matched_types:
                itsm_user_groups[rule_obj.itsm_action["action_id"]].extend(rule_obj.user_groups)
            if AssignActionType.AI_ANALYSIS in rule_obj.matched_types:
                ai_action = rule_obj.actions[AssignActionType.AI_ANALYSIS]
                if "alert_chat_ids" in ai_action:
                    for key in ("alert_chat_ids", "incident_chat_ids"):
                        ai_groups[key].extend(ai_action[key])
                else:
                    ai_groups["user_groups"].extend(
                        ai_action.get("user_groups", rule_obj.assign_rule.get("user_groups", []))
                    )
            noise_scopes.update(rule_obj.matched_noise_scopes)
            if noise_rule is None and AssignActionType.NOISE in rule_obj.matched_types:
                noise_rule = rule_obj
            new_rule_snaps[str(rule_obj.rule_id)] = rule_obj.snapshot()

        if self.notification_pass or NoiseScope.AI in noise_scopes or ai_groups:
            # 老规则通过追加标签触发 AI；显式动作裁决后由告警构造器统一写系统标签。
            additional_tags = [tag for tag in additional_tags if tag["key"] != AI_ANALYZE_TAG]
        # 计算结果只表达实际生效方向，给旧执行端的停发兼容位由建档时单独写入快照。
        result = {
            "ai_analysis": {key: list(dict.fromkeys(ids)) for key, ids in ai_groups.items()} or None,
            "noise": False,
        }
        if noise_scopes:
            result["noise_scopes"] = [scope for scope in NoiseScope.ALL if scope in noise_scopes]
        self.matched_rule_info.update(
            {
                "notice_appointees": list(dict.fromkeys(notice_user_groups)),
                "follow_groups": list(dict.fromkeys(follow_groups)),
                "itsm_actions": {
                    action_id: list(dict.fromkeys(groups)) for action_id, groups in itsm_user_groups.items()
                },
                "dispatch_result": result,
                "severity": min(all_severity, default=0),
                "additional_tags": additional_tags,
                # 噪声流水引用实际标记噪声的组，其余情况保留最高生效组。
                "group_info": (noise_rule or self.matched_rules[0]).assign_group(),
            }
        )
        # 重试和升级只继承生效规则。告警详情另存所有实际命中的配置。
        self.alert.extra_info["rule_snaps"] = new_rule_snaps
        self.matched_rule_info["rule_snaps"].update(new_rule_snaps)

    def run_match(self):
        """
        执行规则适配
        """
        self.matched_rules = self.get_matched_rules()
        if self.matched_rules:
            self.get_matched_rule_info()
            if self.severity:
                self.alert.severity = self.severity
                self.alert.extra_info["severity_source"] = self.severity_source
            if self.additional_tags:
                self.update_assign_tags()

    def get_alert_log(self, evaluated_at=None):
        """
        获取告警分派流水日志
        """
        if not self.matched_rules:
            # 如果没有适配到告警规则，忽略
            return
        current_time = evaluated_at if evaluated_at is not None else int(time.time())
        if self.severity and self.severity != self.origin_severity:
            logger.info(
                "Change alert(%s) severity from %s to %s by rule", self.alert.id, self.origin_severity, self.severity
            )
            content = _("告警适配到自动分派规则组${}$, 级别由【{}】调整至【{}】").format(
                self.matched_group_info["group_name"],
                EVENT_SEVERITY_DICT.get(self.origin_severity, self.origin_severity),
                EVENT_SEVERITY_DICT.get(self.severity, self.severity),
            )
        else:
            content = _("告警适配到自动分派规则组${}$, 级别维持【{}】不变").format(
                self.matched_group_info["group_name"],
                EVENT_SEVERITY_DICT.get(self.alert.severity, self.alert.severity),
            )
        description = {
            "text": content,
            # ?bizId={bk_biz_id}#/alarm-dispatch?group_id={group_id}
            "router_info": {
                "router_name": "alarm-dispatch",
                "params": {"biz_id": self.bk_biz_id, "group_id": self.matched_group_info["group_id"]},
            },
            "action_plugin_type": "assign",
            "dispatch_evaluation": {
                "status": "matched",
                "evaluated_at": current_time,
                "matched_rules": self.matched_rule_info["matched_rules"],
                "dispatch_result": self.matched_rule_info["dispatch_result"],
            },
        }
        if self.notification_pass:
            # 通知重试不能把当前规则或当前时间记作首次治理裁决。
            description.pop("dispatch_evaluation")
        alert_log = dict(
            op_type=AlertLog.OpType.ACTION,
            event_id=current_time,
            alert_id=self.alert.id,
            severity=self.severity or self.alert.severity,
            description=json.dumps(description),
            create_time=current_time,
            time=current_time,
        )
        return alert_log

    def update_assign_tags(self):
        """
        更新分派的tags
        :return:
        """
        assign_tags = {item["key"]: item for item in self.alert.assign_tags}
        additional_tags = {item["key"]: item for item in self.matched_rule_info["additional_tags"]}
        assign_tags.update(additional_tags)
        self.alert.assign_tags = list(assign_tags.values())

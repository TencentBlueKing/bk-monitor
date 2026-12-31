/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */
import { isEqual } from 'lodash';

import { normalizeIds, readRule, writeRule } from '@/pages/alarm-governance/transform';
import { modes } from '@/pages/alarm-governance/utils/rules';

import type { MatchedRule, RuleSnapshot } from '@/pages/alarm-center/typings/governance';
import type {
  ActionDTO,
  Condition,
  DispatchDTO,
  Mode,
  NoiseScope,
  Rule,
  RuleGroup,
  RuleTag,
  SavedRuleDTO,
  Upgrade,
} from '@/pages/alarm-governance/typings';

export type Comparison = 'changed' | 'unchanged' | 'unknown';

export interface RuleDiff {
  conditions: RuleDiffValue<Condition[]>;
  enabled: RuleDiffValue<boolean>;
  groupName: RuleDiffValue<string>;
  modes: RuleDiffValue<Mode[]>;
  nowRule: Rule;
  priority: RuleDiffValue<number>;
  thenRule?: Rule;
  ai: {
    active: boolean;
    alertChatIds: RuleDiffValue<string[]>;
    incidentChatIds: RuleDiffValue<string[]>;
    legacyTeams: RuleDiffValue<number[]>;
  };
  dispatch: {
    active: boolean;
    notice: RuleDiffValue<boolean>;
    process: RuleDiffValue<{ enabled: boolean; id: number }>;
    severity: RuleDiffValue<number>;
    tags: RuleDiffValue<RuleTag[]>;
    teams: RuleDiffValue<number[]>;
    upgrade: RuleDiffValue<Upgrade>;
    userType: RuleDiffValue<SavedRuleDTO['user_type']>;
  };
  noise: {
    active: boolean;
    remark: RuleDiffValue<string>;
    scopes: RuleDiffValue<NoiseScope[]>;
  };
}

export interface RuleDiffValue<T> {
  after?: T;
  before?: T;
  changed: boolean;
}

export function compareRule(
  snapshot: RuleSnapshot | undefined,
  current: SavedRuleDTO,
  hit: MatchedRule,
  group: RuleGroup
): Comparison {
  if (hit.group_id !== group.id || (hit.priority != null && hit.priority !== group.priority)) return 'changed';
  const name = snapshot?.group_name ?? hit.group_name;
  if (name && name !== group.name) return 'changed';
  if (!snapshot) return 'unknown';

  const then = readSnapshot(snapshot, hit.rule_id);
  const now = readRule(current);
  if (then.unsupported || now.unsupported) return 'unknown';
  // 只比较配置字段，忽略动作执行进度、展示别名和动态分组的运行时展开结果。
  const comparable = (rule: Rule) => {
    const data = writeRule({ ...rule, omitDispatchConfig: false });
    data.additional_tags = data.additional_tags.map(({ key, value }) => ({ key, value }));
    return data;
  };
  const before = comparable(then);
  const after = comparable(now);
  const expanded = !snapshot.configured_conditions && now.conditions.some(item => item.field === 'dynamic_group');
  const incomplete =
    !before.conditions.length || (expanded && !then.conditions.some(item => item.field === 'dynamic_group'));
  if (incomplete) before.conditions = after.conditions;
  if (
    !Array.isArray(snapshot.actions) ||
    snapshot.actions.some(action => !action?.action_type) ||
    !Array.isArray(snapshot.user_groups) ||
    snapshot.is_enabled == null ||
    (then.noise && !then.noise.scopes.length)
  ) {
    return 'unknown';
  }
  // 旧快照未记载的属性不能拿编辑器默认值充当原配置。
  const missingAttributes = snapshot.alert_severity == null || !Array.isArray(snapshot.additional_tags);
  if (snapshot.alert_severity == null) before.alert_severity = after.alert_severity;
  if (!Array.isArray(snapshot.additional_tags)) before.additional_tags = after.additional_tags;
  if (snapshot.user_type && current.user_type && snapshot.user_type !== current.user_type) return 'changed';
  if (!isEqual(before, after)) return 'changed';
  return incomplete || missingAttributes ? 'unknown' : 'unchanged';
}

/** 将快照转换成只读规则，保留原始匹配条件。没有方向的旧标噪不能补成两个已配置的方向。 */
export function readSnapshot(snapshot: RuleSnapshot, ruleId: number): Rule {
  const actions: ActionDTO[] = [];
  const config: DispatchDTO = {};
  for (const action of Array.isArray(snapshot.actions) ? snapshot.actions : []) {
    if (!action?.action_type) continue;
    if (action.action_type === 'ai_analysis') {
      if (action.is_enabled === false) continue;
      const { alert_chat_ids, incident_chat_ids, user_groups } = action;
      config.ai_analysis = {
        ...(alert_chat_ids && { alert_chat_ids }),
        ...(incident_chat_ids && { incident_chat_ids }),
        ...(user_groups && { user_groups }),
      };
    } else if (action.action_type === 'noise') {
      if (action.is_enabled === false) continue;
      config.noise = true;
      config.noise_scopes = action.noise_scopes ?? [];
      config.noise_remark = action.remark;
    } else {
      actions.push(action);
    }
  }
  return readRule({
    ...snapshot,
    id: ruleId,
    conditions: snapshotConditions(snapshot),
    user_groups: Array.isArray(snapshot.user_groups) ? snapshot.user_groups : [],
    additional_tags: snapshot.additional_tags?.filter(tag => tag?.key && tag.value != null),
    actions,
    dispatch_config: config,
  });
}

/** 丢失任一条件后整个表达式都不可靠，尤其不能把残余的 OR 分支当作完整配置。 */
function snapshotConditions(snapshot: RuleSnapshot) {
  const conditions = snapshot.configured_conditions ?? snapshot.conditions;
  return Array.isArray(conditions) && conditions.every(item => item?.field && Array.isArray(item.value))
    ? conditions
    : undefined;
}

const same = <T>(then: T | undefined, now: T | undefined, comparable: boolean): RuleDiffValue<T> => ({
  after: now,
  before: then,
  changed: comparable && !isEqual(then, now),
});

const ruleModes = (rule: Rule): Mode[] => modes.filter(mode => !!rule[mode]);

const normalizedTags = (tags: RuleTag[]): RuleTag[] => tags.map(({ key, value }) => ({ key, value }));

const dispatchTeams = (rule?: Rule) => (rule?.dispatch ? rule.teams : undefined);
const dispatchProcess = (rule?: Rule) => (rule?.dispatch ? rule.process : undefined);
const dispatchNotice = (rule?: Rule) => (rule?.dispatch && rule.notice ? rule.notice.enabled : undefined);
const dispatchUpgrade = (rule?: Rule) =>
  rule?.dispatch && rule.notice?.enabled && rule.notice.upgrade?.enabled ? rule.notice.upgrade : undefined;

/** 结构化对比匹配时快照与当前配置，供详情差异弹窗逐项高亮。 */
export function diffRule(
  snapshot: RuleSnapshot | undefined,
  current: Rule,
  hit: MatchedRule,
  group: RuleGroup
): RuleDiff {
  const thenRule = snapshot ? readSnapshot(snapshot, hit.rule_id) : undefined;
  const validActions =
    !!snapshot && Array.isArray(snapshot.actions) && snapshot.actions.every(action => !!action?.action_type);
  const validTeams = !!snapshot && Array.isArray(snapshot.user_groups);
  const validTags = !!snapshot && Array.isArray(snapshot.additional_tags);
  const validSeverity = !!snapshot && snapshot.alert_severity != null;
  const validEnabled = !!snapshot && snapshot.is_enabled != null;
  const validConditions = !!snapshot && (snapshotConditions(snapshot)?.length ?? 0) > 0;
  const expandedConditions =
    !!snapshot && !snapshot.configured_conditions && current.conditions.some(item => item.field === 'dynamic_group');
  const comparableConditions =
    !!thenRule &&
    validConditions &&
    !(expandedConditions && !thenRule.conditions.some(item => item.field === 'dynamic_group'));

  const thenName = snapshot?.group_name || hit.group_name || undefined;
  const thenPriority = hit.priority != null ? hit.priority : undefined;
  const thenModes = thenRule && validActions ? ruleModes(thenRule) : undefined;
  const nowModes = ruleModes(current);

  const thenAI = thenRule && validActions ? thenRule.ai : undefined;
  const nowAI = current.ai;
  const thenAlert = thenAI && !thenAI.legacy ? normalizeIds(thenAI.alertChatIds) : undefined;
  const nowAlert = nowAI && !nowAI.legacy ? normalizeIds(nowAI.alertChatIds) : undefined;
  const thenIncident = thenAI && !thenAI.legacy ? normalizeIds(thenAI.incidentChatIds) : undefined;
  const nowIncident = nowAI && !nowAI.legacy ? normalizeIds(nowAI.incidentChatIds) : undefined;
  const thenLegacy = thenAI?.legacy ? (thenAI.legacy.user_groups ?? thenRule?.teams ?? []) : undefined;
  const nowLegacy = nowAI?.legacy ? (nowAI.legacy.user_groups ?? current.teams) : undefined;

  const thenNoise = thenRule && validActions ? thenRule.noise : undefined;
  const nowNoise = current.noise;
  const comparableNoise = !!thenRule && validActions && !(thenNoise && !thenNoise.scopes.length);

  return {
    nowRule: current,
    thenRule,
    groupName: {
      before: thenName,
      after: group.name,
      changed: !!thenName && thenName !== group.name,
    },
    priority: {
      before: thenPriority,
      after: group.priority,
      changed: thenPriority != null && thenPriority !== group.priority,
    },
    enabled: same(thenRule && validEnabled ? thenRule.enabled : undefined, current.enabled, !!thenRule && validEnabled),
    conditions: same(
      thenRule && validConditions ? thenRule.conditions : undefined,
      current.conditions,
      comparableConditions
    ),
    modes: same(thenModes, nowModes, !!thenRule && validActions),
    dispatch: {
      active: !!(thenModes?.includes('dispatch') || current.dispatch),
      teams: same(
        thenRule && validTeams ? dispatchTeams(thenRule) : undefined,
        dispatchTeams(current),
        !!thenRule && validTeams
      ),
      userType: {
        before: snapshot?.user_type,
        after: current.userType,
        changed: !!snapshot?.user_type && !!current.userType && snapshot.user_type !== current.userType,
      },
      process: same(
        thenRule && validActions ? dispatchProcess(thenRule) : undefined,
        dispatchProcess(current),
        !!thenRule && validActions
      ),
      notice: same(
        thenRule && validActions ? dispatchNotice(thenRule) : undefined,
        dispatchNotice(current),
        !!thenRule && validActions
      ),
      upgrade: same(
        thenRule && validActions ? dispatchUpgrade(thenRule) : undefined,
        dispatchUpgrade(current),
        !!thenRule && validActions
      ),
      severity: same(
        thenRule && validSeverity ? thenRule.severity : undefined,
        current.severity,
        !!thenRule && validSeverity
      ),
      tags: same(
        thenRule && validTags ? normalizedTags(thenRule.tags) : undefined,
        normalizedTags(current.tags),
        !!thenRule && validTags
      ),
    },
    ai: {
      active: !!(thenAI || nowAI),
      alertChatIds: same(thenAlert ?? [], nowAlert ?? [], !!thenRule && validActions),
      incidentChatIds: same(thenIncident ?? [], nowIncident ?? [], !!thenRule && validActions),
      legacyTeams: same(thenLegacy, nowLegacy, !!thenRule && validActions),
    },
    noise: {
      active: !!(thenNoise || nowNoise),
      scopes: same(thenNoise ? thenNoise.scopes : undefined, nowNoise ? nowNoise.scopes : undefined, comparableNoise),
      remark: {
        before: thenNoise?.remark,
        after: nowNoise?.remark,
        changed: comparableNoise && (thenNoise?.remark ?? '').trim() !== (nowNoise?.remark ?? '').trim(),
      },
    },
  };
}

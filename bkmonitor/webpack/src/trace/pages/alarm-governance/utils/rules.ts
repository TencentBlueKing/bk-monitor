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
import { cloneDeep, isEqual } from 'lodash';

import { emptyAnalysis, writeRule } from '../transform';

import type { BatchKey, ChangeSet, Condition, Mode, Rule, RuleGroup, Translate } from '../typings';

export const modes: Mode[] = ['dispatch', 'ai', 'noise'];
export const modeNames = { dispatch: '告警分派', ai: 'AI 分析', noise: '标记为噪声' };
export const batchNames = {
  teams: '告警组',
  conditions: '匹配规则',
  upgrade: '通知升级',
  process: '流程',
  severity: '等级调整',
  tags: '追加标签',
  enabled: '状态',
  ai: 'AI 分析',
};
export const batchKeys = Object.keys(batchNames) as BatchKey[];
export const methodNames = {
  eq: 'in',
  neq: 'not in',
  include: 'like',
  exclude: 'not like',
  reg: 'regex',
  nreg: 'nregex',
  issuperset: '⊇',
};
export const severityNames = ['不调整', '致命', '预警', '提醒'];
export const modeList = (rule: Rule) => modes.filter(mode => !!rule[mode]);

export interface DraftErrors {
  group: GroupErrors;
  rows: Map<string, RuleErrors>;
}

export type GroupErrors = Partial<Record<'name' | 'priority' | 'rules', string>>;

export interface RuleCellErrors {
  actions?: string;
  conditions?: string;
  enabled?: string;
}

export type RuleErrors = Partial<
  Record<
    | 'alertChatIds'
    | 'conditions'
    | 'enabled'
    | 'groupId'
    | 'incidentChatIds'
    | 'legacy'
    | 'modes'
    | 'process'
    | 'remark'
    | 'scopes'
    | 'severity'
    | 'tags'
    | 'teams'
    | 'upgradeInterval'
    | 'upgradeTeams',
    string
  >
>;

interface SearchLabels {
  fieldMap: Map<string, { alias?: string }>;
  processes: Map<number, string>;
  teams: Map<number, string>;
  valueNames: Map<string, Map<string, string>>;
}

/** 先按每行原有的处理方式判断能否批改，避免为修改一个字段顺带启用分派或通知。 */
export function batchReason(rule: Rule, field: BatchKey, t: Translate): string {
  if (rule.unsupported) return t('规则含有暂不支持的动作');
  if (field === 'conditions' || field === 'enabled') return '';
  if (rule.noise) return t('标噪规则不执行此动作');
  if (field === 'ai') return '';
  if (!rule.dispatch) return t('未配置告警分派');
  if (field === 'upgrade' && !rule.notice?.enabled) return t('未启用通知');
  return '';
}

export function canEdit(group: RuleGroup, bizId: number) {
  return !!group && group.editable && group.bizId === bizId && group.version === 2;
}

export function changedRules(change: ChangeSet) {
  const original = new Map(change.base.rules.map(rule => [rule.id, rule]));
  return change.draft.rules.filter(
    rule => !original.has(rule.id) || !isEqual(writeRule(rule), writeRule(original.get(rule.id)))
  );
}

export function groupErrors(
  group: RuleGroup,
  groups: RuleGroup[],
  base: RuleGroup,
  t: Translate,
  ruleCount?: number
): GroupErrors {
  const errors: GroupErrors = {};
  const name = group.name.trim();
  const others = groups.filter(item => item.id !== group.id);
  if (!name) errors.name = t('请输入规则组名称');
  else if (name.length > 128) errors.name = t('规则组名称最多 128 个字符');
  else if (/^(集成内置|Datalink BuiltIn)/.test(name))
    errors.name = t('规则组名称不能以集成内置或 Datalink BuiltIn 开头');
  else if (/\p{Extended_Pictographic}/u.test(name)) errors.name = t('规则组名称不能包含表情符号');
  else if (others.some(item => item.name === name)) errors.name = t('规则组名称已存在');
  // 历史组可能使用负优先级。仅在创建或主动调整时应用当前范围和唯一性约束。
  if (!base?.id || base.priority !== group.priority) {
    if (!Number.isInteger(group.priority) || group.priority < 1 || group.priority > 10000) {
      errors.priority = t('优先级必须为 1 至 10000 的整数');
    } else if (others.some(item => item.priority === group.priority)) errors.priority = t('规则组优先级已存在');
  }
  if (!group.id && ruleCount === 0) errors.rules = t('新建规则组至少需要一条规则');
  return errors;
}

/** 列表、调试和历史均可搜索真实匹配键、原始 ID 或展示名称。历史组名只能由快照传入。 */
export function matchesRule(rule: Rule, name: string, keyword: string, labels?: SearchLabels) {
  if (!keyword) return true;
  const contains = (text?: number | string) =>
    String(text ?? '')
      .toLowerCase()
      .includes(keyword);
  return (
    contains(name) ||
    contains(rule.groupId) ||
    contains(rule.id) ||
    rule.tags.some(contains) ||
    contains(rule.noise?.remark) ||
    rule.ai?.alertChatIds.some(contains) ||
    rule.ai?.incidentChatIds.some(contains) ||
    (rule.process && (contains(rule.process.id) || contains(labels?.processes.get(rule.process.id)))) ||
    [...rule.teams, ...(rule.notice?.upgrade?.teams ?? [])].some(
      id => contains(id) || contains(labels?.teams.get(id))
    ) ||
    rule.conditions.some(
      item =>
        contains(item.field) ||
        contains(labels?.fieldMap.get(item.field)?.alias) ||
        item.values.some(value => contains(value) || contains(labels?.valueNames.get(item.field)?.get(value)))
    )
  );
}

export function nextPriority(groups: RuleGroup[]) {
  if (!groups.length) return 100;
  const max = Math.max(...groups.map(group => group.priority));
  const value = max + (max % 5 === 0 ? 5 : 10 - (max % 5));
  return value > 0 && value < 10000 ? value : undefined;
}

export function patchRule(source: Rule, field: BatchKey, form: Rule): Rule {
  const rule = cloneDeep(source);
  switch (field) {
    case 'conditions':
      // 条件的顺序和连接符共同决定匹配范围。整套替换，并让每个目标行拥有独立副本。
      rule.conditions = cloneDeep(form.conditions);
      break;
    case 'teams':
      rule.teams = [...form.teams];
      break;
    case 'upgrade':
      // 批量停用只改变开关，不能用批改表单的默认间隔和空升级组覆盖各行原配置。
      if (form.notice.upgrade?.enabled) rule.notice.upgrade = cloneDeep(form.notice.upgrade);
      else if (rule.notice.upgrade) rule.notice.upgrade.enabled = false;
      break;
    case 'process':
      rule.process = cloneDeep(form.process);
      break;
    case 'severity':
      rule.severity = form.severity;
      break;
    case 'tags':
      rule.tags = [...form.tags];
      break;
    case 'enabled':
      rule.enabled = form.enabled;
      break;
    case 'ai':
      rule.ai = cloneDeep(form.ai);
      break;
  }
  return rule;
}

export function previewPatch(row: Rule, field: BatchKey, form: Rule, t: Translate) {
  let reason = batchReason(row, field, t);
  if (!reason && field === 'ai' && !form.ai && !row.dispatch) reason = t('关闭后没有其他处理方式');
  const next = reason ? row : patchRule(row, field, form);
  // 按实际写入内容去掉无变化的行，避免只选中了相同值的组也触发整组替换。
  if (!reason && isEqual(writeRule(row), writeRule(next))) reason = t('该字段与当前值一致');
  return { row, reason, next };
}
export function removeCondition(rows: Condition[], index: number) {
  const next = rows.filter((_, i) => i !== index);
  if (next[index] && (index === 0 || rows[index].join === 'or')) {
    // A OR (B AND C) 去掉 B 后保留 A OR C，避免跨组拼接。
    next[index] = { ...next[index], join: index === 0 ? '' : 'or' };
  }
  return next;
}
/** 检索面板确认时会填入 AND。以原行的连接符为准，空字符串与缺失的值数组也必须区分。 */
export function replaceCondition(rows: Condition[], index: number, value: Omit<Condition, 'join'>) {
  const next = rows.slice();
  next[index] = { ...value, join: rows[index]?.join ?? (index ? 'and' : '') };
  return next;
}
/** 接口反馈只针对提交时的值。修正一个控件时保留同一规则内其余未改动的反馈。 */
export function retainFieldErrors(errors: RuleErrors, before: Rule, after: Rule): RuleErrors {
  const result = { ...errors };
  if (before.groupId !== after.groupId) return {};
  for (const field of ['conditions', 'teams', 'tags', 'enabled', 'process', 'severity'] as const) {
    if (result[field] && !isEqual(before[field], after[field])) delete result[field];
  }
  if (before.notice?.upgrade?.interval !== after.notice?.upgrade?.interval) delete result.upgradeInterval;
  if (!isEqual(before.notice?.upgrade?.teams, after.notice?.upgrade?.teams) || !isEqual(before.teams, after.teams)) {
    delete result.upgradeTeams;
  }
  if (!after.notice?.upgrade?.enabled) {
    delete result.upgradeInterval;
    delete result.upgradeTeams;
  }
  for (const field of ['alertChatIds', 'incidentChatIds', 'legacy'] as const) {
    if (result[field] && !isEqual(before.ai?.[field], after.ai?.[field])) delete result[field];
  }
  if (!isEqual(before.noise?.scopes, after.noise?.scopes)) delete result.scopes;
  if (before.noise?.remark !== after.noise?.remark) delete result.remark;
  if (!isEqual(before, after)) delete result.modes;
  return result;
}

/** 单条、仅配置处理方式和批改共用同一套约束。批改只校验实际替换的字段及其关联约束。 */
export function ruleErrors(rule: Rule, t: Translate, scope: 'actions' | 'rule' | BatchKey = 'rule'): RuleErrors {
  const errors: RuleErrors = {};
  const full = scope === 'rule' || scope === 'actions';
  if (scope === 'rule' || scope === 'conditions') {
    const message = validateConditions(rule.conditions, t);
    if (message) errors.conditions = message;
  }
  if (full && rule.unsupported) errors.modes = t('规则含有暂不支持的动作');
  else if (full && rule.noise) {
    if (rule.dispatch || rule.process?.enabled || rule.notice?.enabled || rule.ai) {
      errors.modes = t('标记为噪声与其他处理方式互斥');
    }
    if (!rule.noise.scopes.length || rule.noise.scopes.some(scope => !['dispatch', 'ai'].includes(scope))) {
      errors.scopes = t('请至少选择一个降噪方向');
    }
  } else if ((full || scope === 'ai') && !rule.dispatch && !rule.ai && !rule.noise) {
    errors.modes = t('请至少选择一种处理方式');
  }
  if ((full || scope === 'teams') && rule.dispatch && !rule.teams.length) errors.teams = t('请选择告警组');
  if (full || scope === 'tags') {
    const message = validateTags(rule.tags, t);
    if (message) errors.tags = message;
  }
  const upgrade = rule.notice?.upgrade;
  if ((full || scope === 'upgrade' || scope === 'teams') && rule.notice?.enabled && upgrade?.enabled) {
    if (!Number.isInteger(upgrade.interval) || upgrade.interval <= 0)
      errors.upgradeInterval = t('升级间隔必须为正整数');
    if (!upgrade.teams.length) errors.upgradeTeams = t('请选择升级告警组');
    else if (upgrade.teams.some(id => rule.teams.includes(id)))
      errors.upgradeTeams = t('升级告警组不能与首次通知组重复');
    // 批改首次通知组时，只有首次通知组选择器可以修正与现有升级组的冲突。
    if (scope === 'teams') {
      const message = errors.teams || errors.upgradeInterval || errors.upgradeTeams;
      return message ? { teams: message } : {};
    }
  }
  if (full && rule.ai?.legacy && !rule.id) errors.legacy = t('请重新配置 AI 分析通知群');
  if ((full || scope === 'ai') && rule.ai && !rule.ai.legacy) {
    for (const field of ['alertChatIds', 'incidentChatIds'] as const) {
      const ids = rule.ai[field];
      if (!ids.length || ids.some(id => typeof id !== 'string' || !id.trim() || /[,，]/.test(id))) {
        errors[field] =
          field === 'alertChatIds'
            ? t('请填写告警分析的企微群 ID，每项填写一个 ID')
            : t('请填写故障分析的企微群 ID，每项填写一个 ID');
      }
    }
  }
  return errors;
}

/** 仅针对当前选中的草稿调整互斥项。取消抽屉始终取回打开前的快照。 */
export function toggleMode(source: Rule, mode: Mode, active: boolean): Rule {
  const rule = cloneDeep(source);
  if (mode === 'noise') {
    if (active) {
      clearDispatch(rule);
      rule.ai = undefined;
      rule.noise = { scopes: ['dispatch', 'ai'], remark: '' };
    } else rule.noise = undefined;
  } else {
    if (active) rule.noise = undefined;
    if (mode === 'dispatch') {
      if (active) {
        rule.dispatch = true;
        rule.notice ??= { enabled: true };
      } else clearDispatch(rule);
    } else rule.ai = active ? rule.ai || emptyAnalysis() : undefined;
  }
  return rule;
}

/** 删除意图来自明确的用户操作，不能从当前列表缺失的记录反推。 */
export function validateChange(change: ChangeSet, bizId: number, groups: RuleGroup[], t: Translate) {
  const { base, draft, deleted } = change;
  if (base.group.id !== draft.group.id || draft.group.bizId !== bizId || base.group.bizId !== bizId) {
    return t('规则组归属不一致');
  }
  if (base.group.id && !canEdit(base.group, bizId)) return t('当前规则组不可编辑或不支持 R2');
  const groupError = validateGroup(draft.group, groups, base.group, t, draft.rules.length);
  if (groupError) return groupError;
  // 逐一移除草稿中保留的原 ID，剩余集合必须与显式删除清单完全相同，防止漏传或重复提交。
  const ids = new Set(base.rules.map(rule => rule.id));
  if (
    ids.size !== base.rules.length ||
    base.rules.some(
      row => !Number.isSafeInteger(row.id) || row.id <= 0 || row.groupId !== base.group.id || row.bizId !== bizId
    )
  ) {
    return t('原始规则不完整，请重新加载');
  }
  const existing = new Map(base.rules.map(row => [row.id, row]));
  for (const [index, rule] of draft.rules.entries()) {
    if ((rule.groupId != null && rule.groupId !== draft.group.id) || (rule.bizId != null && rule.bizId !== bizId)) {
      return t('规则 ID 重复或归属不一致');
    }
    if (rule.id !== undefined) {
      const original = existing.get(rule.id);
      if (
        !ids.delete(rule.id) ||
        rule.groupId !== draft.group.id ||
        rule.bizId !== bizId ||
        (rule.ai?.legacy && !isEqual(rule.ai.legacy, original.ai?.legacy))
      ) {
        return t('规则 ID 重复或归属不一致');
      }
      if (original.unsupported) return t('规则含有暂不支持的动作');
    }
    const error = validateRule(rule, t);
    if (error) return t('第 {index} 行，{error}', { index: index + 1, error });
  }
  if (ids.size !== deleted.length || deleted.some(id => !ids.delete(id))) return t('存在未确认的删除项，已阻止保存');
  return '';
}

export function validateConditions(conditions: Condition[], t: Translate) {
  if (!conditions.length) return t('请设置匹配规则');
  for (const condition of conditions) {
    if (!condition.field?.trim() || !condition.values.length) return t('请填写完整的匹配条件');
    if (condition.field === 'dynamic_group' && condition.method !== 'eq') return t('动态分组只支持 in');
    if (!Object.hasOwn(methodNames, condition.method)) return t('暂不支持此匹配方式');
    if (condition.method === 'reg' || condition.method === 'nreg') {
      try {
        for (const value of condition.values) new RegExp(value);
      } catch {
        return t('正则表达式无效');
      }
    }
  }
  return '';
}

export function validateField(rule: Rule, field: BatchKey, t: Translate) {
  return Object.values(ruleErrors(rule, t, field))[0] ?? '';
}

export function validateGroup(
  group: RuleGroup,
  groups: RuleGroup[],
  base: RuleGroup,
  t: Translate,
  ruleCount?: number
) {
  return Object.values(groupErrors(group, groups, base, t, ruleCount))[0] ?? '';
}

export function validateRule(rule: Rule, t: Translate, actionsOnly = false) {
  return Object.values(ruleErrors(rule, t, actionsOnly ? 'actions' : 'rule'))[0] ?? '';
}

function clearDispatch(rule: Rule) {
  rule.dispatch = false;
  rule.teams = [];
  rule.notice = undefined;
  rule.process = undefined;
  rule.severity = 0;
  rule.tags = [];
  rule.tagNames = {};
}

function validateTags(tags: string[], t: Translate) {
  const keys = new Set<string>();
  for (const tag of tags) {
    const parts = tag.split(/[:=]/).map(v => v.trim());
    if (parts.length !== 2 || !parts.every(Boolean) || /[<>&"'`]/.test(tag))
      return t('标签格式应为 key:value 或 key=value');
    if (keys.has(parts[0])) return t('标签键不能重复');
    keys.add(parts[0]);
  }
  return '';
}

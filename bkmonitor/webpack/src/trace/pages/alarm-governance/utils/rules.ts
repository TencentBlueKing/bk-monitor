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

import { emptyAnalysis, tagText, writeRule } from '../transform';

import type { BatchKey, ChangeSet, Condition, Mode, Rule, RuleGroup, Translate } from '../typings';

/** 处理方式的展示顺序 */
export const modes: Mode[] = ['dispatch', 'ai', 'noise'];
/** 处理方式对应的展示名称 */
export const modeNames = { dispatch: '告警分派', ai: 'AI 分析', noise: '标记为噪声' };
/** 批量编辑字段对应的展示名称 */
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
/** 可选的批量编辑字段清单，由展示名称映射派生 */
export const batchKeys = Object.keys(batchNames) as BatchKey[];
/** 匹配操作符对应的展示名称，同时作为受支持操作符的白名单 */
export const methodNames = {
  eq: 'in',
  neq: 'not in',
  include: 'like',
  exclude: 'not like',
  reg: 'regex',
  nreg: 'nregex',
  issuperset: '⊇',
};
/** 等级调整选项的展示名称，下标即等级值，0 表示不调整 */
export const severityNames = ['不调整', '致命', '预警', '提醒'];
/**
 * 取规则当前启用的处理方式
 * @description 按固定的展示顺序返回，用于互斥校验与结果分组
 * @param {Rule} rule - 待检查的规则
 * @returns {Mode[]} 已启用的处理方式列表
 */
export const modeList = (rule: Rule) => modes.filter(mode => !!rule[mode]);

/**
 * 草稿的校验反馈集合
 * @description 组级反馈与按行标识索引的规则级反馈分开存放
 */
export interface DraftErrors {
  /** 后端未提供行号的跨字段错误，只能展示在表单顶部。 */
  form?: string;
  /** 组级字段的反馈 */
  group: GroupErrors;
  /** 按草稿行标识索引的规则级反馈 */
  rows: Map<string, RuleErrors>;
}

/**
 * 规则组字段的校验反馈
 * @description 仅记录存在错误的字段，取值可直接展示
 */
export type GroupErrors = Partial<Record<'name' | 'priority' | 'rules', string>>;

/**
 * 规则单元格的校验反馈
 * @description 用于表格单元格级别的错误标注
 */
export interface RuleCellErrors {
  /** 处理方式相关的反馈 */
  actions?: string;
  /** 匹配条件相关的反馈 */
  conditions?: string;
  /** 启用状态相关的反馈 */
  enabled?: string;
}

/**
 * 规则字段的校验反馈
 * @description 仅记录存在错误的字段，取值可直接展示；批改时按字段范围裁剪
 */
export type RuleErrors = Partial<
  Record<
    | 'alertChatIds'
    | 'analysis'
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

/**
 * 搜索时可用的展示名称映射
 * @description 让关键字既能匹配原始 ID 与值，也能匹配字段别名和候选项名称
 */
interface SearchLabels {
  /** 字段到别名信息的映射 */
  fieldMap: Map<string, { alias?: string }>;
  /** 流程 ID 到展示名称的映射 */
  processes: Map<number, string>;
  /** 告警组 ID 到展示名称的映射 */
  teams: Map<number, string>;
  /** 字段与值到展示名称的二级映射 */
  valueNames: Map<string, Map<string, string>>;
}

/** 批改只展示当前字段。首次通知组与升级组冲突时，当前可修改的是首次通知组。 */
export function batchErrorField(field: BatchKey, key: keyof RuleErrors): keyof RuleErrors | undefined {
  if (field === key) return key;
  if (field === 'teams' && key === 'upgradeTeams') return 'teams';
  if (field === 'upgrade' && ['upgradeTeams', 'upgradeInterval', 'modes'].includes(key)) return key;
  if (field === 'ai' && ['analysis', 'alertChatIds', 'incidentChatIds', 'modes'].includes(key)) return key;
  return undefined;
}

/**
 * 判断规则是否允许按字段批量批改
 * @description 规则含不支持的动作时始终阻止；匹配条件与启用状态跳过后续限制，避免为改单个字段顺带启用分派或通知；
 *              返回空串表示允许批改，否则返回可直接展示的阻止原因
 * @param {Rule} rule - 待批改的规则
 * @param {BatchKey} field - 待批改的字段
 * @param {Translate} t - 文案翻译函数
 * @returns {string} 阻止原因，允许批改时为空串
 */
export function batchReason(rule: Rule, field: BatchKey, t: Translate): string {
  if (rule.unsupported) return t('规则含有暂不支持的动作');
  if (field === 'conditions' || field === 'enabled') return '';
  if (rule.noise) return t('标噪规则不执行此动作');
  if (field === 'ai') return '';
  if (!rule.dispatch) return t('未配置告警分派');
  if (field === 'upgrade' && !rule.notice?.enabled) return t('未启用通知');
  return '';
}

/**
 * 判断规则组是否可编辑
 * @description 需位于当前业务、editable 为 true 且配置版本 version 为 2
 * @param {RuleGroup} group - 待判断的规则组
 * @param {number} bizId - 当前业务 ID
 * @returns 是否可编辑
 */
export function canEdit(group: RuleGroup, bizId: number) {
  return !!group && group.editable && group.bizId === bizId && group.version === 2;
}

/**
 * 取出相对基线发生变化的草稿规则
 * @description 按实际写入内容比较，新增行一律视为变化
 * @param {ChangeSet} change - 整组替换的变更集
 * @returns 发生变化的规则列表
 */
export function changedRules(change: ChangeSet) {
  const original = new Map(change.base.rules.map(rule => [rule.id, rule]));
  return change.draft.rules.filter(
    rule => !original.has(rule.id) || !isEqual(writeRule(rule), writeRule(original.get(rule.id)))
  );
}

/**
 * 计算规则组字段的校验反馈
 * @description 校验名称、优先级与规则条数；优先级的范围和唯一性仅在创建或主动调整时校验，保留历史负优先级
 * @param {RuleGroup} group - 当前草稿组
 * @param {RuleGroup[]} groups - 已有规则组列表，用于唯一性判断
 * @param {RuleGroup} base - 打开前的基线组
 * @param {Translate} t - 文案翻译函数
 * @param {number} [ruleCount] - 当前草稿规则条数，用于新建组的必填校验
 * @returns {GroupErrors} 组级字段的校验反馈
 */
export function groupErrors(
  group: RuleGroup,
  groups: RuleGroup[],
  base: RuleGroup,
  t: Translate,
  ruleCount?: number
): GroupErrors {
  /** 组级字段反馈累加器 */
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

/**
 * 判断规则是否命中搜索关键字
 * @description 支持列表、调试和历史搜索真实匹配键、原始 ID 或展示名称，范围涵盖组名、规则与组 ID、标签、
 *              备注、条件值及候选项名称；历史组名需由调用方传入快照值，关键字为空时直接命中
 * @param {Rule} rule - 待匹配的规则
 * @param {string} name - 规则组名称，由调用方传入
 * @param {string} keyword - 已归一化的搜索关键字
 * @param {SearchLabels} [labels] - 可选的展示名称映射
 * @returns 是否命中关键字
 */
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
    rule.tags.some(tag => contains(tagText(tag))) ||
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

/**
 * 计算下一个建议优先级
 * @description 空列表返回 100；否则取最大优先级并按 5 的步长递增至下一个 5 的倍数，结果不在 1~9999 时返回 undefined
 * @param {RuleGroup[]} groups - 已有规则组列表
 * @returns 建议优先级，无可用值时为 undefined
 */
export function nextPriority(groups: RuleGroup[]) {
  if (!groups.length) return 100;
  const max = Math.max(...groups.map(group => group.priority));
  const value = max + (max % 5 === 0 ? 5 : 10 - (max % 5));
  return value > 0 && value < 10000 ? value : undefined;
}

/**
 * 按字段把批改表单的值应用到单条规则
 * @description 先深拷贝原行再仅替换目标字段，不修改原规则；集合或嵌套结构均建立独立副本
 * @param {Rule} source - 待批改的原规则
 * @param {BatchKey} field - 本次批改的字段
 * @param {Rule} form - 批改表单提供的规则值
 * @returns {Rule} 批改后的新规则
 */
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
      rule.tags = cloneDeep(form.tags);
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

/**
 * 预览单条规则的批改结果
 * @description 先判定阻止原因，关闭 AI 后无其他处理方式也会阻止；若批改结果与实际写入内容一致则返回阻止原因，
 *              否则返回原行、原因与预览行
 * @param {Rule} row - 待批改的原行
 * @param {BatchKey} field - 本次批改的字段
 * @param {Rule} form - 批改表单提供的规则值
 * @param {Translate} t - 文案翻译函数
 * @returns 原行、阻止原因与预览后的行
 */
export function previewPatch(row: Rule, field: BatchKey, form: Rule, t: Translate) {
  /** 当前行的阻止原因，非空时不应用批改 */
  let reason = batchReason(row, field, t);
  if (!reason && field === 'ai' && !form.ai && !row.dispatch) reason = t('关闭后没有其他处理方式');
  const next = reason ? row : patchRule(row, field, form);
  // 按实际写入内容去掉无变化的行，避免只选中了相同值的组也触发整组替换。
  if (!reason && isEqual(writeRule(row), writeRule(next))) reason = t('该字段与当前值一致');
  return { row, reason, next };
}
/**
 * 删除指定位置的条件
 * @description 删除后按原连接符修正后继项，避免跨组拼接
 * @param {Condition[]} rows - 原条件列表
 * @param {number} index - 待删除的下标
 * @returns {Condition[]} 新的条件列表
 */
export function removeCondition(rows: Condition[], index: number) {
  const next = rows.filter((_, i) => i !== index);
  if (next[index] && (index === 0 || rows[index].join === 'or')) {
    // A OR (B AND C) 去掉 B 后保留 A OR C，避免跨组拼接。
    next[index] = { ...next[index], join: index === 0 ? '' : 'or' };
  }
  return next;
}
/**
 * 替换指定下标的条件并沿用原连接符
 * @description 检索面板确认时会填入 AND，必须保留原行的连接符；空字符串连接符与缺失连接符语义不同，需分别保留
 * @param {Condition[]} rows - 原条件列表
 * @param {number} index - 待替换的下标
 * @param {Omit<Condition, 'join'>} value - 检索面板确认的条件值，不含连接符
 * @returns {Condition[]} 新的条件列表
 */
export function replaceCondition(rows: Condition[], index: number, value: Omit<Condition, 'join'>) {
  const next = rows.slice();
  next[index] = { ...value, join: rows[index]?.join ?? (index ? 'and' : '') };
  return next;
}
/**
 * 修正字段后清理已失效的接口校验反馈
 * @description 接口反馈只针对提交时的值；逐字段对比前后值清除已修正的反馈，整条规则有变化时清除 modes，
 *              组归属变化时整体清空
 * @param {RuleErrors} errors - 原有的字段反馈
 * @param {Rule} before - 修正前的规则
 * @param {Rule} after - 修正后的规则
 * @returns {RuleErrors} 保留下来的字段反馈
 */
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
  if (!after.notice?.enabled || !after.notice.upgrade?.enabled) {
    delete result.upgradeInterval;
    delete result.upgradeTeams;
  }
  for (const field of ['alertChatIds', 'incidentChatIds', 'legacy'] as const) {
    if (result[field] && !isEqual(before.ai?.[field], after.ai?.[field])) delete result[field];
  }
  if (!isEqual(before.ai, after.ai)) delete result.analysis;
  if (!isEqual(before.noise?.scopes, after.noise?.scopes)) delete result.scopes;
  if (before.noise?.remark !== after.noise?.remark) delete result.remark;
  if (!isEqual(before, after)) delete result.modes;
  return result;
}

/**
 * 计算规则字段的校验反馈
 * @description 单条保存、仅配置处理方式与批改共用同一套约束；按 scope 决定完整校验或单字段校验，
 *              批改只校验实际替换的字段及其关联约束
 * @param {Rule} rule - 待校验的规则
 * @param {Translate} t - 文案翻译函数
 * @param {'actions' | 'rule' | BatchKey} [scope] - 校验范围：actions 为处理方式，rule 为整条规则，其余为单个批改字段；默认 rule
 * @returns {RuleErrors} 规则级字段的校验反馈
 */
export function ruleErrors(rule: Rule, t: Translate, scope: 'actions' | 'rule' | BatchKey = 'rule'): RuleErrors {
  /** 规则级字段反馈累加器 */
  const errors: RuleErrors = {};
  /** 是否执行整条规则或处理方式级校验 */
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

/**
 * 切换规则的处理方式并清理互斥配置
 * @description 暂存标噪前的处理方式，取消标噪恢复整套配置，直接选择另一种方式仅恢复被选中的配置。
 * @param {Rule} source - 当前草稿规则
 * @param {Mode} mode - 要切换的处理方式
 * @param {boolean} active - 是否启用该方式
 * @returns {Rule} 切换后的新规则
 */
export function toggleMode(source: Rule, mode: Mode, active: boolean): Rule {
  const rule = cloneDeep(source);
  const previous = rule.noise?.previous;
  if (mode === 'noise') {
    if (active && !rule.noise) {
      const { ai, dispatch, notice, process, severity, tags, teams } = rule;
      rule.noise = {
        scopes: ['dispatch', 'ai'],
        remark: '',
        previous: { ai, dispatch, notice, process, severity, tags, teams },
      };
      clearDispatch(rule);
      rule.ai = undefined;
    } else if (!active) {
      if (previous) Object.assign(rule, previous);
      rule.noise = undefined;
    }
  } else {
    if (active) rule.noise = undefined;
    if (mode === 'dispatch') {
      if (active) {
        if (previous?.dispatch) Object.assign(rule, previous, { ai: undefined });
        rule.dispatch = true;
        // 已有仅 ITSM 的配置不能在恢复时自动增加通知。
        if (!previous?.dispatch) rule.notice ??= { enabled: true };
      } else clearDispatch(rule);
    } else rule.ai = active ? rule.ai ?? previous?.ai ?? emptyAnalysis() : undefined;
  }
  return rule;
}

/**
 * 校验整组替换的变更集并返回首个阻止原因
 * @description 删除意图只能来自显式删除清单，不能由当前草稿缺失反推；校验组归属、基线完整性、逐行约束与删除清单一致性，
 *              原规则含不支持的动作，或草稿携带的历史 AI 配置与基线不一致时同样阻止保存
 * @param {ChangeSet} change - 整组替换的变更集
 * @param {number} bizId - 当前业务 ID
 * @param {RuleGroup[]} groups - 已有规则组列表
 * @param {Translate} t - 文案翻译函数
 * @returns {string} 阻止保存的原因，校验通过时为空串
 */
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
  /** 基线规则按 ID 建立的对照表 */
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

/**
 * 校验匹配条件列表
 * @description 检查非空、字段与值完整性、dynamic_group 仅允许 eq、操作符白名单和正则合法性
 * @param {Condition[]} conditions - 待校验的条件列表
 * @param {Translate} t - 文案翻译函数
 * @returns {string} 首个错误文案，通过时为空串
 */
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

/**
 * 取单字段校验的首个错误文案
 * @description 用于批改表单按字段即时校验
 * @param {Rule} rule - 待校验的规则
 * @param {BatchKey} field - 本次批改的字段
 * @param {Translate} t - 文案翻译函数
 * @returns {string} 首个错误文案，通过时为空串
 */
export function validateField(rule: Rule, field: BatchKey, t: Translate) {
  return Object.values(ruleErrors(rule, t, field))[0] ?? '';
}

/**
 * 取规则组校验的首个错误文案
 * @description 复用组级反馈计算，按字段顺序返回第一项
 * @param {RuleGroup} group - 当前草稿组
 * @param {RuleGroup[]} groups - 已有规则组列表
 * @param {RuleGroup} base - 打开前的基线组
 * @param {Translate} t - 文案翻译函数
 * @param {number} [ruleCount] - 当前草稿规则条数
 * @returns {string} 首个错误文案，通过时为空串
 */
export function validateGroup(
  group: RuleGroup,
  groups: RuleGroup[],
  base: RuleGroup,
  t: Translate,
  ruleCount?: number
) {
  return Object.values(groupErrors(group, groups, base, t, ruleCount))[0] ?? '';
}

/**
 * 取规则校验的首个错误文案
 * @description 复用规则级反馈计算，按字段顺序返回第一项
 * @param {Rule} rule - 待校验的规则
 * @param {Translate} t - 文案翻译函数
 * @param {boolean} [actionsOnly] - 是否仅校验处理方式相关约束（跳过匹配条件）
 * @returns {string} 首个错误文案，通过时为空串
 */
export function validateRule(rule: Rule, t: Translate, actionsOnly = false) {
  return Object.values(ruleErrors(rule, t, actionsOnly ? 'actions' : 'rule'))[0] ?? '';
}

/**
 * 清除分派方式及其关联配置
 * @description 原地重置分派开关、通知组、通知、流程、等级与标签（含展示名称）
 * @param {Rule} rule - 待清理的规则
 */
function clearDispatch(rule: Rule) {
  rule.dispatch = false;
  rule.teams = [];
  rule.notice = undefined;
  rule.process = undefined;
  rule.severity = 0;
  rule.tags = [];
}

/**
 * 校验追加标签列表
 * @description 检查 key:value 或 key=value 格式、非法字符与标签键重复
 * @param {Rule['tags']} tags - 待校验的标签列表
 * @param {Translate} t - 文案翻译函数
 * @returns {string} 首个错误文案，通过时为空串
 */
function validateTags(tags: Rule['tags'], t: Translate) {
  /** 已出现的标签键集合，用于查重 */
  const keys = new Set<string>();
  for (const { key, value } of tags) {
    if (!key.trim() || !value.trim() || /[<>&"'`]/.test(key + value))
      return t('标签格式应为 key:value 或 key=value');
    if (keys.has(key)) return t('标签键不能重复');
    keys.add(key);
  }
  return '';
}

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

import { writeRule } from '../transform';

import type { Catalog, GroupData, Lookups, MatchGroup, Rule, RuleGroup, TimeWindow, Translate } from '../typings';
import type { DraftDTO, SaveResultDTO } from '../typings/api';
import type { DraftErrors, RuleErrors } from '../utils/rules';
import type { useMatchRuleFields } from '@/hooks/use-match-rule-fields';

export interface Access {
  manage: boolean;
  teams: boolean;
  view: boolean;
}

/** 真实接口和 Mock 共用的能力边界。未提供 history 时页面展示未接入提示，不能用当前规则调试代替历史。 */
export interface GovernanceSource {
  mock: boolean;
  resourceUrl?: string;
  create: (group: RuleGroup) => Promise<RuleGroup>;
  createFields: () => MatchFields;
  debug: (range: TimeWindow, draft?: GroupData) => Promise<MatchGroup[]>;
  destroy: (id: number) => Promise<void>;
  group: (id: number) => Promise<RuleGroup>;
  groups: () => Promise<RuleGroup[]>;
  history?: (range: TimeWindow) => Promise<MatchGroup[]>;
  lookups: (teams: boolean) => Promise<Lookups>;
  permissions: () => Promise<Access>;
  rules: (ids: number[]) => Promise<Rule[]>;
  save: (body: DraftDTO) => Promise<SaveResultDTO>;
  users: (keyword: string, limit: number) => Promise<{ count: number; list: { id: string; name: string }[] }>;
}

export type MatchFields = Pick<
  ReturnType<typeof useMatchRuleFields>,
  'fetchAllData' | 'fetchStrategyDimensions' | 'fields' | 'getValueFn' | 'valueMap'
>;

interface ApiFailure {
  data?: ApiFailure;
  error_details?: string | { detail?: unknown; popup_message?: unknown };
  message?: unknown;
  rules?: unknown[];
}

export async function catalog(source: GovernanceSource): Promise<Catalog> {
  const groups = (await source.groups()).sort((a, b) => b.priority - a.priority);
  const rules: Rule[] = [];
  // 非空的 assign_group_ids 走无分页查询。分块限制 URL 长度，不截断组内规则。
  for (let i = 0; i < groups.length; i += 60) {
    const ids = groups.slice(i, i + 60).map(group => group.id);
    rules.push(...(await source.rules(ids)));
  }
  return { groups, rules };
}

export function errorText(error: unknown, fallback: string, draft?: GroupData, t?: Translate) {
  const e = error as ApiFailure;
  const details = e?.data?.error_details ?? e?.error_details;
  const detail = typeof details === 'string' ? details : details?.popup_message || details?.detail;
  const message = detail || e?.data?.message || e?.message || (typeof error === 'string' ? error : '');
  const issues = e?.data?.data?.rules ?? e?.data?.rules ?? e?.rules ?? (message as ApiFailure)?.rules;
  const form = e?.data?.data ?? e?.data ?? e;
  if (draft && t) {
    const group = groupMessages(fieldMap(form));
    // 服务端下标属于实际提交数组，不能按筛选、排序后的表格下标定位。
    const rows = (Array.isArray(issues) ? issues : [])
      .map((issue, i) => {
        const reason = messages(issue);
        const id = draft.rules[i]?.id;
        return reason && t('第 {index} 行，{error}', { index: i + 1, error: (id ? `#${id} · ` : '') + reason });
      })
      .filter(Boolean);
    const reasons = [...Object.values(group), ...rows];
    if (reasons.length) return reasons.join(' / ');
  }
  const fields = [
    'name',
    'group_name',
    'priority',
    'settings',
    'dispatch_config',
    'conditions',
    'actions',
    'user_groups',
    'additional_tags',
  ];
  return (
    messages(message) ||
    fields
      .map(key => messages(form?.[key]))
      .filter(Boolean)
      .join(' · ') ||
    fallback
  );
}

/** 仅识别接口明示的字段，绝不从自然语言推断出错控件。下标必须在提交快照中解析。 */
export function readFieldErrors(error: unknown, draft: GroupData): DraftErrors | undefined {
  const e = error as ApiFailure;
  const body = fieldMap(e?.data?.data ?? e?.data ?? e);
  const result: DraftErrors = { group: groupMessages(body), rows: new Map() };
  const rules = body.rules ?? fieldMap(body.message).rules;
  if (Array.isArray(rules))
    rules.forEach((item, index) => {
      const row = draft.rules[index];
      if (!row || !item) return;
      const issue = fieldMap(item);
      const errors: RuleErrors = {};
      const add = (key: keyof RuleErrors, detail: unknown) => {
        const message = messages(detail);
        if (message) errors[key] = [errors[key], message].filter(Boolean).join(' · ');
      };
      add('conditions', issue.conditions);
      add('enabled', issue.is_enabled);
      add('teams', issue.user_groups);
      add('tags', issue.additional_tags);
      add('severity', issue.alert_severity);
      const config = fieldMap(issue.dispatch_config);
      const ai = fieldMap(config.ai_analysis);
      add('alertChatIds', ai.alert_chat_ids);
      add('incidentChatIds', ai.incident_chat_ids);
      add('scopes', config.noise_scopes);
      add('remark', config.noise_remark);
      if (!errors.alertChatIds && !errors.incidentChatIds && !errors.scopes && !errors.remark)
        add('modes', issue.dispatch_config);
      if (Array.isArray(issue.actions)) {
        for (const action of issue.actions) {
          add('process', action?.action_id);
          add('upgradeInterval', action?.upgrade_config?.upgrade_interval);
          add('upgradeTeams', action?.upgrade_config?.user_groups);
        }
      }
      if (!errors.process && !errors.upgradeInterval && !errors.upgradeTeams) add('modes', issue.actions);
      if (Object.keys(errors).length) result.rows.set(row.key, errors);
    });
  if (result.rows.size || Object.keys(result.group).length) return result;
}

export async function readGroupData(source: GovernanceSource, id: number, t: Translate): Promise<GroupData> {
  const [group, rules] = await Promise.all([source.group(id), source.rules([id])]);
  if (
    group.id !== id ||
    !Number.isSafeInteger(id) ||
    id <= 0 ||
    rules.some(
      rule => rule.groupId !== id || rule.bizId !== group.bizId || !Number.isSafeInteger(rule.id) || rule.id <= 0
    ) ||
    new Set(rules.map(rule => rule.id)).size !== rules.length
  ) {
    throw new Error(t('原始规则不完整，请重新加载'));
  }
  return { group, rules };
}

/** 组设置整体比较，规则按 ID 比较可写内容，忽略接口返回顺序和本地行键的变化。 */
export function sameSnapshot(left: GroupData, right: GroupData) {
  if (!isEqual(left.group, right.group) || left.rules.length !== right.rules.length) return false;
  const rows = new Map(right.rules.map(row => [row.id, row]));
  return left.rules.every(
    row =>
      rows.has(row.id) &&
      !!row.unsupported === !!rows.get(row.id).unsupported &&
      isEqual(writeRule(row), writeRule(rows.get(row.id)))
  );
}

function fieldMap(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function groupMessages(body: Record<string, unknown>) {
  // 异常对象本身也有 name，不能把网络异常类型当成规则组名称错误。
  const name =
    messages(body.group_name) ||
    (!(body instanceof Error) &&
      (!body.message || Array.isArray(body.name)) &&
      Object.hasOwn(body, 'name') &&
      messages(body.name));
  const priority = messages(body.priority);
  return { ...(name && { name }), ...(priority && { priority }) };
}

function messages(value: unknown, depth = 0): string {
  if (typeof value === 'string') return value;
  if (!value || typeof value !== 'object' || depth > 5) return '';
  return Object.values(value)
    .map(item => messages(item, depth + 1))
    .filter(Boolean)
    .join(' · ');
}

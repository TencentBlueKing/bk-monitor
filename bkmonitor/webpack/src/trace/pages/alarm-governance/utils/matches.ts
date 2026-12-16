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
import { matchesRule } from './rules';

import type { MatchGroup, Mode, Rule, Sample } from '../typings';
import type { ActionType } from '../typings/api';

export interface MatchRow {
  effective: boolean;
  groupId: null | number;
  groupName: string;
  key: string;
  priority: number;
  rule: Rule;
  sample: Sample;
}

const actionTypes: Record<Mode, ActionType[]> = {
  dispatch: ['notice', 'itsm'],
  ai: ['ai_analysis'],
  noise: ['noise'],
};

export const reasonKeys = {
  higher_priority_same_type: '更高优先级的同类动作已生效',
  higher_priority_ordinary: '更高优先级的非噪声动作已放行该方向',
  ordinary_at_same_priority: '同级非噪声动作优先',
  noise_won: '更高优先级的噪声已拦截该方向',
  strategy_only_notice: '策略仅使用默认通知，不参与分派方向裁决',
};

export type ResultGroup = ReturnType<typeof groupMatches>[number];

export function countAlerts(rows: MatchRow[]) {
  return new Set(rows.filter(row => row.effective).map(row => row.sample.id)).size;
}

export function groupMatches(groups: MatchGroup[], rows: MatchRow[], mode: Mode, search: string) {
  // resultRows 保留了样本所属规则的对象引用。按引用聚合可区分同一草稿中多条尚无 ID 的规则。
  const byRule = new Map<Rule, MatchRow[]>();
  for (const row of rows) {
    if (!byRule.has(row.rule)) byRule.set(row.rule, []);
    byRule.get(row.rule).push(row);
  }
  return groups
    .map(group => {
      const rules = group.matches
        .map(match => ({
          ...match,
          rows: byRule.get(match.rule) ?? [],
        }))
        .filter(match => match.rows.length || (!search.trim() && match.rule[mode] && !match.samples.length));
      return { ...group, rules };
    })
    .filter(group => group.rules.length);
}

/** 行的生效动作、压制与整条告警的裁决不是同一个维度。按行分类，不重新计算优先级。 */
export function resultRows(
  groups: MatchGroup[],
  mode: Mode,
  search = '',
  labels?: Parameters<typeof matchesRule>[3]
): MatchRow[] {
  const keyword = search.trim().toLowerCase();
  const rows: MatchRow[] = [];
  const types = actionTypes[mode];
  for (const group of groups) {
    for (const { rule, samples } of group.matches) {
      const hitRule = matchesRule(rule, group.name, keyword, labels);
      for (const [index, sample] of samples.entries()) {
        if (!hitRule && !sample.name?.toLowerCase().includes(keyword)) continue;
        const byScope = mode === 'noise' && sample.noiseScopes.length > 0;
        const suppressed =
          types.some(type => sample.suppressed[type]) ||
          (mode === 'noise' && !!Object.keys(sample.blockedScopes).length);
        // 仅调整等级或追加标签也算生效，此时接口允许 action_types 为空。
        const propertyOnly = mode === 'dispatch' && !sample.actions.length && !sample.inactive && rule.dispatch;
        const effective =
          !sample.inactive && (byScope || propertyOnly || types.some(type => sample.actions.includes(type)));
        if (!effective && !suppressed && !(sample.inactive && rule[mode])) continue;
        rows.push({
          key: [group.id, rule.key, sample.id, index].join('/'),
          groupId: group.id,
          groupName: group.name,
          priority: group.priority,
          rule,
          sample,
          effective,
        });
      }
    }
  }
  return rows;
}

/** 摘要按命中次数和受影响告警数分别统计。完全被压制的记录单列，不计入受影响告警。 */
export function sampleStats(groups: MatchGroup[]) {
  const ids = new Set<string>();
  let suppressed = 0;
  let count = 0;
  for (const group of groups) {
    count += group.count;
    for (const match of group.matches) {
      for (const sample of match.samples) {
        if (sample.inactive) suppressed++;
        else ids.add(sample.id);
      }
    }
  }
  return { count, unique: ids.size, suppressed };
}

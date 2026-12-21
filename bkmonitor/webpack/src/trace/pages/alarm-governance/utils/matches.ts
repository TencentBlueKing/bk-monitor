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
import type { ActionType, NoiseScope } from '../typings/api';

/**
 * 结果列表的单行数据
 * @description 由规则与告警样本组合而成，携带所在组的展示信息
 */
export interface MatchRow {
  /** 该行是否生效 */
  effective: boolean;
  /** 所属规则组 ID，尚无 ID 的组为 null */
  groupId: null | number;
  /** 所属规则组名称 */
  groupName: string;
  /** 行的稳定标识，由组、规则、样本和下标拼成 */
  key: string;
  /** 所属规则组优先级 */
  priority: number;
  /** 关联的草稿规则对象引用 */
  rule: Rule;
  /** 关联的告警样本 */
  sample: Sample;
}

/** 各处理方式对应的动作类型，用于判定行的生效与压制 */
const actionTypes: Record<Mode, ActionType[]> = {
  dispatch: ['notice', 'itsm'],
  ai: ['ai_analysis'],
  noise: ['noise'],
};

/** 后端压制原因枚举到中文展示文案的映射 */
export const reasonKeys = {
  higher_priority_same_type: '更高优先级的同类动作已生效',
  higher_priority_ordinary: '更高优先级的非噪声动作已放行该方向',
  ordinary_at_same_priority: '同级非噪声动作优先',
  noise_won: '更高优先级的噪声已拦截该方向',
  strategy_only_notice: '策略仅使用默认通知，不参与分派方向裁决',
};

/** 方向优先于旧全局标志。没有裁决、没有阻断、旧版全局阻断分别展示，不能用规则配置补猜。 */
export function resolveNoiseScopes(result: Sample['result']): NoiseScope[] | 'all' | undefined {
  if (!result) return undefined;
  if (result.noise_scopes?.length) return result.noise_scopes;
  return result.noise ? 'all' : [];
}

/**
 * 分组后结果组的类型
 * @description 由 groupMatches 的返回值元素推导，附带按规则聚合的行集合
 */
export type ResultGroup = ReturnType<typeof groupMatches>[number];

/**
 * 统计生效行涉及的告警数
 * @description 按样本 ID 去重，同一告警被多条规则命中只计一次
 * @param {MatchRow[]} rows - 结果行集合
 * @returns {number} 受影响的告警数
 */
export function countAlerts(rows: MatchRow[]) {
  return new Set(rows.filter(row => row.effective).map(row => row.sample.id)).size;
}

/**
 * 将结果行按规则聚合回规则组
 * @description 以规则对象引用为键区分尚无 ID 的同键规则；搜索为空时为已启用该处理方式但无样本的规则保留空明细占位，
 *              并剔除无命中且无展示必要的组与规则
 * @param {MatchGroup[]} groups - 调试预览的规则组集合
 * @param {MatchRow[]} rows - 已生成的结果行
 * @param {Mode} mode - 当前处理方式
 * @param {string} search - 当前搜索关键字，非空时不补充空明细占位
 * @returns 附带行集合的结果组列表
 */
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

/**
 * 按处理方式生成结果列表行并判定单行生效与压制
 * @description 行级只依据生效动作或压制原因分类，不重新计算整条告警的裁决与优先级；规则或样本名称命中关键字时保留；
 *              仅调整等级或追加标签算作分派生效，噪声模式下存在降噪方向即视为生效
 * @param {MatchGroup[]} groups - 调试预览的规则组集合
 * @param {Mode} mode - 当前处理方式
 * @param {string} [search] - 搜索关键字，默认空串
 * @param {Parameters<typeof matchesRule>[3]} [labels] - 可选的展示名称映射
 * @returns {MatchRow[]} 结果行集合
 */
export function resultRows(
  groups: MatchGroup[],
  mode: Mode,
  search = '',
  labels?: Parameters<typeof matchesRule>[3]
): MatchRow[] {
  const keyword = search.trim().toLowerCase();
  /** 结果行累加器 */
  const rows: MatchRow[] = [];
  /** 当前处理方式对应的动作类型集合 */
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

/**
 * 统计数据摘要的命中次数、受影响告警数与完全压制样本数
 * @description 命中次数直接累加组级统计；受影响告警按未压制样本 ID 去重，完全被压制的记录单列且不计入受影响告警
 * @param {MatchGroup[]} groups - 调试预览的规则组集合
 * @returns 命中次数、去重告警数和完全压制数
 */
export function sampleStats(groups: MatchGroup[]) {
  /** 受影响告警 ID 集合，用于去重 */
  const ids = new Set<string>();
  /** 完全被压制的样本数 */
  let suppressed = 0;
  /** 组级命中次数累加值 */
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

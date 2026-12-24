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

import type { ActionType, HistoryGroup, HistoryRow, MatchGroup, MatchRow, Mode, ResultRow, Rule } from '../typings';

/** 各处理方式对应的动作类型，用于判定行的生效与压制 */
export const actionTypes: Record<Mode, ActionType[]> = {
  dispatch: ['notice', 'itsm'],
  ai: ['ai_analysis'],
  noise: ['noise'],
};

/**
 * 统计生效行涉及的告警数
 * @description 按样本 ID 去重，同一告警被多条规则命中只计一次
 * @param {ResultRow[]} rows - 历史或调试的结果行集合
 * @returns {number} 受影响的告警数
 */
export function countAlerts(rows: ResultRow[]) {
  return new Set(rows.filter(row => row.effective).map(row => row.sample.id)).size;
}

/** 分派服务维护的降噪标记，排除在规则属性配置之外。 */
const reservedHistoryTags = new Set(['is_noise', 'is_dispatch_suppressed', 'is_ai_suppressed']);

/**
 * 按告警时间、告警 ID 依次比较历史样本
 * @description 同一秒内按字符串 ID 排序，保留长 ID 精度。
 * @param {HistorySample} a - 左侧样本
 * @param {HistorySample} b - 右侧样本
 * @returns {number} 升序比较结果，调用方按所需顺序使用
 */
export function compareHistoryAlerts(a: HistoryRow['sample'], b: HistoryRow['sample']) {
  return a.time - b.time || (a.id === b.id ? 0 : a.id < b.id ? -1 : 1);
}

/**
 * 将结果行按规则聚合回规则组
 * @description 以规则对象引用为键区分尚无 ID 的同键规则；搜索为空时为已启用该处理方式但无样本的规则保留空明细占位，
 *              并剔除无命中且无展示必要的组与规则
 * @param {MatchGroup[]} groups - 调试预览的规则组集合
 * @param {MatchRow[]} rows - 已生成的结果行
 * @param {Mode} mode - 当前处理方式
 * @param {string} search - 当前搜索关键字，非空时不补充空明细占位
 * @returns 附带行集合及与展开区一致的命中记录数的结果组列表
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
      const rowCount = rules.reduce((total, match) => total + match.rows.length, 0);
      return { ...group, rules, rowCount };
    })
    .filter(group => group.rules.length);
}

/**
 * 按处理方式生成结果列表行并判定单行生效与压制
 * @description 按生效动作和压制原因分类。搜索匹配规则或样本名称的行。
 * 仅调整等级或追加标签也算分派生效，降噪方向生效的记录计入降噪页签。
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

/**
 * 按历史命中记录派生各页签的结果行
 * @description 生效按样本中的动作、降噪方向或属性入选记录判断。压制与属性未知也可形成展示行。
 * @param {HistoryGroup[]} groups - 当前窗口的历史规则组
 * @param {string} search - 告警名称、规则组名称或 ID、规则 ID、条件的搜索词
 * @param {Parameters<typeof matchesRule>[3]} labels - 条件字段和值的展示名称映射
 * @returns 各页签的排序结果，以及当前窗口中是否存在无法归类的样本
 */
export function selectHistoryRows(groups: HistoryGroup[], search: string, labels: Parameters<typeof matchesRule>[3]) {
  const rows: Record<Mode, HistoryRow[]> = { dispatch: [], ai: [], noise: [] };
  const tabs = Object.keys(rows) as Mode[];
  const keyword = search.trim().toLowerCase();
  const contains = (value?: number | string) =>
    String(value ?? '')
      .toLowerCase()
      .includes(keyword);
  // 完整性提示针对整个查询窗口。是否无法归类独立于搜索结果判断。
  let unclassified = false;

  groups.forEach((group, groupIndex) => {
    const groupMatchesSearch = contains(group.name) || contains(group.id);
    group.matches.forEach((rule, ruleIndex) => {
      const ruleMatchesSearch =
        groupMatchesSearch ||
        contains(rule.id) ||
        rule.conditions?.some(
          item =>
            contains(item.field) ||
            contains(item.method) ||
            contains(labels?.fieldMap.get(item.field)?.alias) ||
            item.values.some(value => contains(value) || contains(labels?.valueNames.get(item.field)?.get(value)))
        );
      const hasAttributes = hasHistoryAttributes(rule);
      rule.samples.forEach((sample, sampleIndex) => {
        let classified = false;
        const searchHit = ruleMatchesSearch || contains(sample.name);
        for (const tab of tabs) {
          const types = actionTypes[tab];
          const selected =
            types.some(type => sample.actions.includes(type)) ||
            (tab === 'dispatch' && sample.attributesSelected === true) ||
            (tab === 'noise' && !!sample.noiseScopes.length);
          const suppressed =
            types.some(type => !!sample.suppressed[type]) ||
            (tab === 'noise' && !!Object.keys(sample.blockedScopes).length);
          // 只用历史属性配置识别需展示的旧样本，是否入选仍由 attributesSelected 决定。
          const unresolvedAttributes =
            tab === 'dispatch' &&
            (sample.attributesSelected === false || (sample.attributesSelected === undefined && hasAttributes));
          if (!selected && !suppressed && !unresolvedAttributes) continue;
          classified = true;
          if (searchHit) {
            rows[tab].push({
              history: true,
              // 同一个组 ID 或规则 ID 可以有多个历史版本，用响应下标区分行键。
              key: [group.id, groupIndex, rule.id, ruleIndex, sample.id, sampleIndex].join('/'),
              groupId: group.id,
              groupName: group.name,
              priority: group.priority,
              rule,
              sample,
              effective: selected && sample.state === 'effective',
            });
          }
        }
        if (!classified) unclassified = true;
      });
    });
  });
  for (const tab of tabs) rows[tab].sort((a, b) => compareHistoryAlerts(b.sample, a.sample));
  return { rows, unclassified };
}

/**
 * 判断历史规则是否配置等级调整或业务标签
 * @param {HistoryGroup['matches'][number]} match - 历史规则版本及其匹配记录
 * @returns {boolean} 快照包含可用于归类的属性调整配置
 */
function hasHistoryAttributes(match: HistoryGroup['matches'][number]) {
  const { snapshot } = match;
  return !!snapshot?.alert_severity || !!snapshot?.additional_tags?.some(tag => !reservedHistoryTags.has(tag.key));
}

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

import { readRule, writeRule } from '../transform';
import { validateChange, validateGroup } from '../utils/rules';
import { populateSamples } from './alerts';
import { createMockFields, searchMockUsers } from './fields';

import type { GovernanceSource } from '../services/source';
import type { GroupData, MatchGroup, RuleGroup, TimeWindow, Translate } from '../typings';
import type { RuleDTO } from '../typings/api';

export const scenarios = [
  'demo',
  'large',
  'empty',
  'error',
  'partial',
  'uncertain',
  'legacy',
  'read-only',
  'no-access',
];
const sessions = new Map<string, GovernanceSource>();

const teams = ['采集负责人', '安全运营组', '运营组', '安全组'].map((name, i) => ({ id: i + 1, name }));
const processes = [
  { id: 9, name: '数据异常跟进流程' },
  { id: 10, name: '应用异常工单' },
];
const groupNames = [
  '置顶的规则组',
  'BKOP 环境计算平台告警分类',
  'BK-BSCP 客户端告警',
  '集成内置-数据采集告警分派',
  '默认规则组',
];
const priorities = [999, 150, 128, -999, 1];

export function createMock(bizId: number, scenario: string, t: Translate, delay = 0): GovernanceSource {
  if (!scenarios.includes(scenario)) throw new Error(t('未知的模拟场景'));
  const wait = () => (delay ? new Promise(resolve => setTimeout(resolve, delay)) : Promise.resolve());
  const access = {
    view: scenario !== 'no-access',
    manage: !['read-only', 'no-access'].includes(scenario),
    teams: scenario !== 'no-access',
  };
  const groups: RuleGroup[] =
    scenario === 'empty'
      ? []
      : groupNames.map((name, index) => ({
          name,
          bizId,
          id: index + 1,
          priority: priorities[index],
          version: scenario === 'legacy' ? 1 : 2,
          settings: { public_conditions: false },
          editable: index !== 3,
          isDefault: index === 4,
        }));
  const epoch = Math.floor(Date.now() / 1000);
  let nextId = 100;
  let rules = Array.from({ length: scenario === 'empty' ? 0 : scenario === 'large' ? 1050 : 9 }, (_, i) => {
    const row = readRule({
      ...example(i),
      id: ++nextId,
      assign_group_id: i < 3 || i > 8 ? 1 : 2 + ((i - 3) % 4),
      bk_biz_id: bizId,
    });
    if (i === 7)
      row.conditions.push({
        field: 'tags.service',
        method: 'eq',
        values: ['long-service-name-'.repeat(10)],
        join: 'or',
      });
    return row;
  });
  const matches = (range: TimeWindow, data?: GroupData): MatchGroup[] => {
    // 与 A5-v2 一致，只在本次模拟中替换目标组。保留其他组参与优先级裁决，不改动已保存配置。
    const list = groups.filter(group => group.id !== data?.group.id);
    const originals = new Map(rules.map(row => [row.id, row]));
    if (data) list.push(data.group);
    const result: MatchGroup[] = list
      .sort((a, b) => b.priority - a.priority)
      .map(group => {
        const groupRules = group === data?.group ? data.rules : rules.filter(row => row.groupId === group.id);
        const rows = groupRules.map(rule => ({
          rule,
          changed:
            !!data &&
            group === data.group &&
            (!originals.has(rule.id) || !isEqual(writeRule(rule), writeRule(originals.get(rule.id)))),
          samples: [],
        }));
        return {
          id: group.id ?? null,
          name: group.name,
          priority: group.priority,
          matches: rows,
          count: 0,
        };
      });
    populateSamples(result, range, epoch);
    return result;
  };
  // 历史查询始终读取初始快照，后续改名、改规则或删除组都不能改写当时的命中记录。
  const snapshot = cloneDeep(matches([0, epoch]));
  let simulateFailure = true;
  function checkView() {
    if (!access.view) throw new Error(t('规则组不存在或无权限'));
  }
  function checkManage(id?: number) {
    const group = groups.find(row => row.id === id);
    if (!access.manage || scenario === 'legacy' || (id != null && !group?.editable)) {
      throw new Error(t('当前规则组不可编辑或不支持 R2'));
    }
    return group;
  }
  return {
    mock: true,
    createFields() {
      checkView();
      return createMockFields();
    },
    async users(keyword, limit) {
      checkView();
      await wait();
      return searchMockUsers(keyword, limit);
    },
    async permissions() {
      await wait();
      return { ...access };
    },
    async groups() {
      checkView();
      await wait();
      if (scenario === 'error' && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟加载失败'));
      }
      return cloneDeep(groups);
    },
    async group(id) {
      checkView();
      const group = groups.find(row => row.id === id);
      if (!group) throw new Error(t('规则组不存在或无权限'));
      return cloneDeep(group);
    },
    async rules(ids) {
      checkView();
      return cloneDeep(rules.filter(row => ids.includes(row.groupId)));
    },
    async lookups(canViewTeams) {
      checkView();
      return cloneDeep({ teams: canViewTeams ? teams : [], processes });
    },
    async create(group) {
      await wait();
      checkManage();
      if (group.bizId !== bizId || group.id != null) throw new Error(t('规则组归属不一致'));
      const issue = validateGroup(group, groups, group, t);
      if (issue) throw new Error(issue);
      const created = { ...cloneDeep(group), name: group.name.trim(), id: ++nextId, editable: true, version: 2 };
      groups.push(created);
      return cloneDeep(created);
    },
    async destroy(id) {
      checkManage(id);
      const index = groups.findIndex(group => group.id === id);
      if (index < 0) throw new Error(t('规则组不存在或无权限'));
      groups.splice(index, 1);
      rules = rules.filter(rule => rule.groupId !== id);
    },
    async debug(range, draft) {
      checkManage(draft?.group.id);
      await wait();
      return cloneDeep(matches(range, draft));
    },
    async history([start, end]) {
      checkView();
      await wait();
      return cloneDeep(snapshot).map(group => {
        for (const match of group.matches) {
          match.samples = match.samples.filter(row => row.time >= start && row.time <= end && !row.inactive);
        }
        group.count = group.matches.reduce((count, match) => count + match.samples.length, 0);
        return group;
      });
    },
    async save(body) {
      await wait();
      const id = body.assign_group_id;
      const group = checkManage(id);
      if (!group || body.bk_biz_id !== bizId) throw new Error(t('规则组归属不一致'));
      if (!Array.isArray(body.rules)) throw new Error(t('原始规则不完整，请重新加载'));
      const base = { group, rules: rules.filter(row => row.groupId === id) };
      const previous = new Map(base.rules.map(row => [row.id, row]));
      const draft = {
        group: {
          ...group,
          name: body.group_name ?? group.name,
          settings: cloneDeep(body.settings ?? {}),
          priority: body.priority,
        },
        rules: body.rules.map(row => {
          // R2 对原 ID 省略 dispatch_config 表示沿用，显式传空对象才是关闭。
          const original = previous.get(row.id);
          const config =
            original && row.dispatch_config === undefined ? writeRule(original).dispatch_config : row.dispatch_config;
          return readRule({ ...row, dispatch_config: config, bk_biz_id: bizId, assign_group_id: id });
        }),
      };
      // 模拟服务端的整组替换语义。客户端的显式删除清单只参与提交前校验，不随请求发送。
      const kept = new Set(draft.rules.map(row => row.id));
      const deleted = base.rules.filter(row => !kept.has(row.id)).map(row => row.id);
      const issue = validateChange({ base, draft, deleted }, bizId, groups, t);
      if (issue) throw new Error(issue);
      // partial 在写入前失败，uncertain 在写入后丢失回执，分别覆盖重试和回读确认两条路径。
      if (scenario === 'partial' && id === 2 && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟保存失败，可重试'));
      }
      const saved = draft.rules.map(row =>
        row.id != null
          ? row
          : readRule({
              ...writeRule(row),
              id: ++nextId,
              bk_biz_id: bizId,
              assign_group_id: id,
            })
      );
      const ids = saved.map(row => row.id);
      Object.assign(group, draft.group, { name: draft.group.name.trim() });
      rules = [...rules.filter(row => row.groupId !== id), ...saved];
      if (scenario === 'uncertain' && simulateFailure) {
        simulateFailure = false;
        throw new Error(t('模拟保存超时'));
      }
      return { bk_biz_id: bizId, assign_group_id: id, rules: ids, aborted_rules: deleted };
    },
  };
}

export function mockSource(bizId: number, scenario: string, t: Translate) {
  // 同一空间和场景复用内存数据，让刷新列表和失败重试能观察到上一次写入。
  const key = `${bizId}:${scenario}`;
  if (!sessions.has(key)) sessions.set(key, createMock(bizId, scenario, t, 240));
  return sessions.get(key);
}

function example(index: number): RuleDTO {
  const both = index % 5 === 0;
  const noise = index % 5 === 2;
  const dispatch = both || index % 5 === 1;
  return {
    is_enabled: index % 8 !== 7,
    conditions: [
      ...(both || noise ? [{ field: 'alert.scenario', value: ['application', 'apm', 'service'] }] : []),
      {
        field: 'alert.metric',
        method: 'eq',
        value: both ? ['memory', 'cpu'] : ['memory', 'cpu', 'latency'],
        condition: 'and',
      },
    ],
    actions: dispatch
      ? [
          {
            action_type: 'notice',
            is_enabled: true,
            upgrade_config: { is_enabled: true, user_groups: [3, 4], upgrade_interval: 10 },
          },
          { action_type: 'itsm', action_id: 9, is_enabled: index !== 6 },
        ]
      : [],
    user_groups: dispatch ? [1, 2] : [],
    dispatch_config: {
      noise,
      ...(noise && { noise_scopes: ['dispatch', 'ai'], noise_remark: index > 3 ? '预期内的测试告警' : '' }),
      ai_analysis:
        both || (!noise && !dispatch)
          ? index === 4
            ? { user_groups: [1] }
            : {
                alert_chat_ids: ['WXIM2748193650'],
                incident_chat_ids: ['WXIM2748193651'],
              }
          : null,
    },
    additional_tags: dispatch ? [{ key: 'idx', value: 'idx_8159_881' }] : [],
    alert_severity: dispatch ? 1 : 0,
  };
}

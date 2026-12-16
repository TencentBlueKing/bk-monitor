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
import type { Condition, MatchGroup, Rule, Sample, TimeWindow } from '../typings';
import type { ActionType, NoiseScope } from '../typings/api';

// 使用固定的告警输入，切换时间窗口和重复预览时可以直接比较修改前后的结果。
const examples = [
  {
    name: 'apm_trace_error_metric',
    metric: 'cpu',
    scenario: 'apm',
    age: 60,
    content: 'SUM(trace 处理请求数) >= 15，当前值 17',
  },
  {
    name: 'K8S 服务事件告警',
    metric: 'latency',
    scenario: 'service',
    age: 3660,
    content: 'COUNT(服务实例数) >= 5，当前值 8',
  },
  {
    name: '应用内存使用率异常',
    metric: 'memory',
    scenario: 'application',
    age: 90000,
    content: '应用内存使用率 > 85%，当前值 93%',
  },
];

type Ordinary = Exclude<ActionType, 'noise'>;

function hits(rule: Rule, fields: Record<string, string[]>) {
  if (!rule.enabled || !rule.conditions.length) return false;
  // OR 分隔条件组，组内按 AND 求值。只有整组匹配成功才能提前返回。
  let hit = true;
  for (const [index, condition] of rule.conditions.entries()) {
    if (index && condition.join === 'or') {
      if (hit) return true;
      hit = true;
    }
    hit = hit && matches(condition, fields);
  }
  return hit;
}

function matches(condition: Condition, fields: Record<string, string[]>) {
  if (!Object.hasOwn(fields, condition.field)) return false;
  const actual = fields[condition.field];
  const { method, values } = condition;
  switch (method) {
    case 'reg':
    case 'nreg': {
      const hit = values.some(value => new RegExp(value).test(actual[0]));
      return method === 'reg' ? hit : !hit;
    }
    case 'issuperset':
      return values.every(value => actual.includes(value.trim()));
    case 'include':
    case 'exclude': {
      const hit = values.some(value => actual.some(item => item.includes(value.trim())));
      return method === 'include' ? hit : !hit;
    }
    default:
      return values.some(value => actual.includes(value.trim())) === (method === 'eq');
  }
}

function sampleFields(index: number): Record<string, string[]> {
  const { name, metric, scenario } = examples[index];
  const service = index === 1;
  return {
    'alert.name': [name],
    'alert.metric': [metric],
    'alert.scenario': [scenario],
    'alert.strategy_id': [service ? '913' : '812'],
    'alert.event_source': [service ? 'demo-events' : 'bkmonitor'],
    'tags.env': [service ? 'test' : 'prod'],
    'tags.service': [service ? 'worker' : 'gateway'],
    'set.bk_set_name': [service ? 'data' : 'web'],
    'module.bk_module_name': [service ? 'cache' : 'api'],
    'host.bk_os_type': ['1'],
    ip: [service ? '192.0.2.11' : '192.0.2.10'],
    bk_cloud_id: [service ? '1' : '0'],
    labels: [service ? '/service/api/' : '/host/cpu/'],
    dynamic_group: [service ? 'dynamic-2' : 'dynamic-1'],
    is_empty_users: [String(service)],
    notice_users: service ? [''] : ['demo-owner', 'demo-ops'],
    zone: [service ? 'zone-c' : 'zone-a'],
    ...(service ? { process: ['worker'] } : { hostname: ['node-01'] }),
  };
}
const scopeOf: Record<Ordinary, NoiseScope> = { notice: 'dispatch', itsm: 'dispatch', ai_analysis: 'ai' };

/** 仅生成开发样本。每条告警拥有一份最终裁决，生效与压制原因则属于各自命中的规则。 */
export function populateSamples(groups: MatchGroup[], [start, end]: TimeWindow, epoch: number) {
  for (const [index, alert] of examples.entries()) {
    const time = epoch - alert.age;
    if (time < start || time > end) continue;
    const fields = sampleFields(index);
    const strategyOnly = index === 2;
    // 先收集所有命中规则的最高优先级，再逐条生成裁决。历史优先级可以为负数，不能用 0 表示未命中。
    const top: Record<Ordinary, number> = { notice: -Infinity, itsm: -Infinity, ai_analysis: -Infinity };
    const noise: Record<NoiseScope, number> = { dispatch: -Infinity, ai: -Infinity };
    const hitsByGroup = groups.flatMap(group =>
      group.matches
        .filter(match => hits(match.rule, fields))
        .map(match => {
          const { rule } = match;
          const actions: Ordinary[] = [];
          if (rule.notice?.enabled) actions.push('notice');
          if (rule.process?.enabled) actions.push('itsm');
          if (rule.ai) actions.push('ai_analysis');
          for (const action of actions) top[action] = Math.max(top[action], group.priority);
          for (const scope of rule.noise?.scopes ?? []) noise[scope] = Math.max(noise[scope], group.priority);
          return { group, match, actions };
        })
    );
    // 通知和 ITSM 各自比较优先级，但共用分派降噪方向。降噪必须严格高于该方向的普通动作才能生效。
    const ordinary = { dispatch: Math.max(top.notice, top.itsm), ai: top.ai_analysis };
    const scopes = (['dispatch', 'ai'] as const).filter(
      scope => !(strategyOnly && scope === 'dispatch') && noise[scope] > ordinary[scope]
    );
    const teams = new Set<number>();
    const processes: Record<string, number[]> = {};
    const alertChats = new Set<string>();
    const incidentChats = new Set<string>();
    let legacy: Set<number> | undefined;
    const result: Sample['result'] = { noise: false, noise_scopes: scopes, itsm_actions: processes, ai_analysis: null };
    for (const { group, match, actions } of hitsByGroup) {
      const { rule } = match;
      const sample: Sample = {
        id: `90071992547409920${index}`,
        name: alert.name,
        content: alert.content,
        time,
        severity: index + 1,
        actions: [],
        suppressed: {},
        noiseScopes: [],
        blockedScopes: {},
        result,
        inactive: false,
      };
      for (const scope of rule.noise?.scopes ?? []) {
        if (strategyOnly && scope === 'dispatch') sample.blockedScopes[scope] = 'strategy_only_notice';
        else if (group.priority < noise[scope]) sample.blockedScopes[scope] = 'higher_priority_same_type';
        else if (group.priority === ordinary[scope]) sample.blockedScopes[scope] = 'ordinary_at_same_priority';
        else if (group.priority < ordinary[scope]) sample.blockedScopes[scope] = 'higher_priority_ordinary';
        else sample.noiseScopes.push(scope);
      }
      if (sample.noiseScopes.length) sample.actions.push('noise');
      for (const action of actions) {
        const scope = scopeOf[action];
        if (strategyOnly && scope === 'dispatch') sample.suppressed[action] = 'strategy_only_notice';
        else if (scopes.includes(scope)) sample.suppressed[action] = 'noise_won';
        else if (group.priority < top[action]) sample.suppressed[action] = 'higher_priority_same_type';
        else sample.actions.push(action);
      }
      sample.inactive = !sample.actions.length && (!!rule.noise || actions.length > 0);
      match.samples.push(sample);
      if (sample.inactive) continue;
      group.count++;
      if (sample.actions.includes('notice')) for (const id of rule.teams) teams.add(id);
      if (sample.actions.includes('itsm')) {
        const id = rule.process.id;
        processes[id] = [...new Set([...(processes[id] ?? []), ...rule.teams])];
      }
      if (sample.actions.includes('ai_analysis')) {
        if (rule.ai.legacy) {
          // 历史空告警组仍表示开启了分析，与关闭 AI 的 null 不同。
          legacy ??= new Set<number>();
          for (const id of rule.ai.legacy.user_groups ?? rule.teams) legacy.add(id);
        }
        for (const id of rule.ai.alertChatIds) alertChats.add(id.trim());
        for (const id of rule.ai.incidentChatIds) incidentChats.add(id.trim());
      }
    }
    result.notice_appointees = [...teams];
    if (alertChats.size)
      result.ai_analysis = { alert_chat_ids: [...alertChats], incident_chat_ids: [...incidentChats] };
    else if (legacy) result.ai_analysis = { user_groups: [...legacy] };
  }
}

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
import { cloneDeep } from 'lodash';

import type { Analysis, GroupData, MatchGroup, Rule, RuleGroup, Sample } from './typings';
import type {
  AnalysisDTO,
  DebugAlertDTO,
  DebugGroupDTO,
  DraftDTO,
  GroupDTO,
  RuleDTO,
  SavedRuleDTO,
} from './typings/api';

let nextRow = 0;
export const newKey = () => `new-${++nextRow}`;
export const emptyAnalysis = (): Analysis => ({ alertChatIds: [], incidentChatIds: [] });

export function cloneRule(source: Rule): Rule {
  const rule = cloneDeep(source);
  // 只有原 ID 可以沿用历史配置。复制产生新规则，历史 AI 配置需在新行补齐两类通知群。
  delete rule.id;
  delete rule.omitDispatchConfig;
  rule.key = newKey();
  if (rule.ai?.legacy) rule.ai = emptyAnalysis();
  return rule;
}

export function newRule(groupId?: number): Rule {
  return {
    key: newKey(),
    groupId,
    enabled: true,
    conditions: [],
    dispatch: false,
    teams: [],
    severity: 0,
    tags: [],
  };
}

export function readGroup(raw: GroupDTO): RuleGroup {
  return {
    id: raw.id,
    bizId: raw.bk_biz_id,
    name: raw.name,
    priority: raw.priority,
    settings: cloneDeep(raw.settings ?? {}),
    editable: raw.edit_allowed === true,
    version: raw.dispatch_config_version,
  };
}

export function readRule(raw: Partial<SavedRuleDTO>, groupId = raw.assign_group_id): Rule {
  const actions = raw.actions || [];
  const notice = actions.find(action => action.action_type === 'notice');
  const process = actions.find(action => action.action_type === 'itsm');
  const upgrade = notice?.upgrade_config;
  const config = raw.dispatch_config;
  const tags = raw.additional_tags ?? [];
  const ai = readAnalysis(config?.ai_analysis);
  const noise = config?.noise
    ? { scopes: config.noise_scopes?.slice() ?? (['dispatch', 'ai'] as const), remark: config.noise_remark ?? '' }
    : undefined;
  return {
    id: raw.id,
    key: raw.id == null ? newKey() : `rule-${groupId}-${raw.id}`,
    groupId,
    bizId: raw.bk_biz_id,
    enabled: raw.is_enabled ?? false,
    conditions: (raw.conditions ?? []).map(item => ({
      field: item.field,
      method: item.method ?? 'eq',
      values: item.value.map(String),
      join: item.condition ?? '',
    })),
    // 接口没有独立的分派开关。无 AI、无降噪的旧规则仍归入分派，包括只调整等级或标签的规则。
    dispatch: !noise && (!ai || !!raw.user_groups?.length || actions.some(a => a.is_enabled !== false)),
    teams: [...(raw.user_groups || [])],
    notice: notice && {
      enabled: notice.is_enabled !== false,
      upgrade: upgrade && {
        enabled: upgrade.is_enabled === true,
        teams: [...(upgrade.user_groups ?? [])],
        interval: upgrade.upgrade_interval ?? 0,
      },
    },
    process: process?.action_id ? { id: process.action_id, enabled: process.is_enabled !== false } : undefined,
    severity: raw.alert_severity ?? 0,
    tags: tags.map(item => `${item.key}:${item.value}`),
    tagNames: Object.fromEntries(
      tags.map(({ key, value, display_key, display_value }) => [`${key}:${value}`, { display_key, display_value }])
    ),
    ai,
    omitDispatchConfig: raw.id != null && config === undefined,
    noise: noise && { scopes: [...noise.scopes], remark: noise.remark },
    // 避免暂未支持的多动作结构在整组保存时被静默截断。
    unsupported:
      actions.length !== Number(!!notice) + Number(!!process) || !!(config?.ai_analysis?.user_groups && !ai?.legacy),
  };
}

function readAnalysis(raw?: AnalysisDTO | null): Analysis | undefined {
  if (!raw) return undefined;
  // 按字段是否存在识别历史结构。新版空数组仍要走双群校验，不能回退为历史配置。
  if (!('alert_chat_ids' in raw) && !('incident_chat_ids' in raw)) {
    return { ...emptyAnalysis(), legacy: cloneDeep(raw) };
  }
  return { alertChatIds: [...(raw.alert_chat_ids || [])], incidentChatIds: [...(raw.incident_chat_ids || [])] };
}

export const normalizeIds = (values: string[]) => [
  ...new Set(values.map(id => (typeof id === 'string' ? id.trim() : id))),
];

export function readMatches(raw: DebugGroupDTO[], draft?: GroupData): MatchGroup[] {
  // 既有行按 ID 关联。停用行可能没有命中明细，新增行按新增草稿自身的顺序关联。
  const originals = new Map(draft?.rules.filter(rule => rule.id != null).map(rule => [rule.id, rule]));
  const pending = draft?.rules.filter(rule => rule.id == null) ?? [];
  let next = 0;
  return raw.map(group => ({
    id: group.group_id,
    name: group.group_name,
    priority: group.priority,
    count: group.alerts_count,
    matches: group.rules.map(item => {
      const source =
        draft && (draft.group.id ?? null) === group.group_id
          ? item.id == null
            ? pending[next++]
            : originals.get(item.id)
          : undefined;
      return {
        rule: source || readRule(item, group.group_id),
        changed: !!item.is_changed,
        samples: [
          ...item.alerts.map(sample => readSample(sample, false)),
          ...(item.suppressed_alerts || []).map(sample => readSample(sample, true)),
        ],
      };
    }),
  }));
}

export function readSample(raw: DebugAlertDTO, inactive: boolean): Sample {
  return {
    id: String(raw.id),
    name: raw.alert_name,
    content: raw.content ?? '',
    severity: raw.severity ?? raw.origin_severity,
    actions: raw.action_types ?? [],
    suppressed: raw.suppressed_actions ?? {},
    noiseScopes: raw.noise_scopes ?? [],
    blockedScopes: raw.suppressed_noise_scopes ?? {},
    result: raw.dispatch_result,
    inactive,
  };
}

/** 调试和保存只共享白名单内的配置，任何样本或本地行键都不能参与写入。 */
export function writeDraft({ group, rules }: GroupData): DraftDTO {
  return {
    bk_biz_id: group.bizId,
    ...(group.id == null ? {} : { assign_group_id: group.id }),
    priority: group.priority,
    group_name: group.name.trim(),
    settings: cloneDeep(group.settings),
    rules: rules.map(writeRule),
  };
}

export function writeRule(rule: Rule): RuleDTO {
  const { notice, process, ai, noise } = rule;
  const upgrade = notice?.upgrade;
  const actions: RuleDTO['actions'] = [];
  // 动作停用时保留参数。若只写启用的动作，整组保存会丢失原有的升级顺序和 ITSM 流程。
  if (notice) {
    actions.push({
      action_type: 'notice',
      is_enabled: notice.enabled,
      ...(upgrade
        ? {
            upgrade_config: {
              is_enabled: upgrade.enabled,
              user_groups: [...upgrade.teams],
              upgrade_interval: upgrade.interval,
            },
          }
        : {}),
    });
  }
  if (process?.id) actions.push({ action_type: 'itsm', is_enabled: process.enabled, action_id: process.id });
  return {
    ...(rule.id == null ? {} : { id: rule.id }),
    is_enabled: rule.enabled,
    user_groups: [...rule.teams],
    conditions: rule.conditions.map(c => ({
      field: c.field,
      method: c.method,
      value: c.values.map(String),
      condition: c.join,
    })),
    actions,
    additional_tags: rule.tags.map(tag => {
      const [key, value] = tag.split(/[:=]/).map(v => v.trim());
      const names = rule.tagNames?.[`${key}:${value}`];
      return {
        key,
        value,
        ...(names?.display_key && { display_key: names.display_key }),
        ...(names?.display_value && { display_value: names.display_value }),
      };
    }),
    alert_severity: rule.severity,
    ...(!rule.omitDispatchConfig || rule.id == null || ai || noise
      ? {
          dispatch_config: {
            ai_analysis: ai
              ? (ai.legacy ?? {
                  alert_chat_ids: normalizeIds(ai.alertChatIds),
                  incident_chat_ids: normalizeIds(ai.incidentChatIds),
                })
              : null,
            noise: !!noise,
            ...(noise && { noise_scopes: [...noise.scopes], noise_remark: noise.remark.trim() }),
          },
        }
      : {}),
  };
}

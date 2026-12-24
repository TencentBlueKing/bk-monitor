import { readSnapshot } from './snapshot';
import { actionTypes } from '@/pages/alarm-governance/utils/matches';
import { modes } from '@/pages/alarm-governance/utils/rules';

import type { AlarmDetail, INotice } from '@/pages/alarm-center/typings/detail';
import type {
  DispatchEvaluation,
  EvaluationStatus,
  IMatchedRuleInfo,
  MatchedRule,
  NotificationSource,
  RuleSnapshot,
} from '@/pages/alarm-center/typings/governance';
import type { ActionType, Mode, NoiseScope, Rule } from '@/pages/alarm-governance/typings';

export type Effect = 'active' | 'inactive' | 'partial' | 'unknown';
export interface RuleRow {
  hit: MatchedRule;
  snapshot?: RuleSnapshot;
  rule?: Rule;
  state: Effect;
  reasons: { action: ActionType | NoiseScope; reason: string }[];
  attributes: boolean;
}

export interface RuleGroupResult {
  id: number;
  name?: string;
  priority?: number;
  matchedAt?: number;
  state: Effect;
  rows: RuleRow[];
}

export interface GovernanceCard {
  mode: Mode;
  groups: RuleGroupResult[];
  inactiveCount?: number;
  showDetails: boolean;
}

interface Notification {
  source: NotificationSource | 'unknown';
  teams?: number[];
  followers?: number[];
}

const sources = new Set(['strategy', 'dispatch', 'none', 'suppressed']);
const statuses = new Set(['matched', 'unmatched', 'failed', 'not_executed']);

/** 方向优先于旧全局标志。缺少裁决时不能用规则配置推断是否拦截。 */
function resolveNoiseScopes(result: IMatchedRuleInfo['dispatch_result']): NoiseScope[] | 'all' | undefined {
  if (!result) return undefined;
  if (result.noise_scopes?.length) return result.noise_scopes;
  return result.noise ? 'all' : [];
}

function notificationFor(
  evaluation: DispatchEvaluation,
  info: IMatchedRuleInfo,
  notice: INotice | undefined,
  scopes: NoiseScope[] | undefined
): Notification {
  const notification = evaluation?.notification;
  if (notification) {
    const { source, user_groups: teams, follow_groups: followers } = notification;
    return { source: sources.has(source) ? source : 'unknown', teams, followers };
  }

  const unknown: Notification = { source: 'unknown' };
  if (!scopes || evaluation?.status === 'failed' || evaluation?.status === 'not_executed') return unknown;
  if (scopes.includes('dispatch')) return { source: 'suppressed' };

  const mode = notice?.options?.assign_mode;
  const strategy: Notification = { source: 'strategy', teams: notice?.user_groups };
  const dispatch: Notification = { source: 'dispatch', teams: info.notice_appointees, followers: info.follow_groups };
  if (!mode?.includes('by_rule')) return mode?.includes('only_notice') ? strategy : unknown;
  const rows = info.matched_rules ?? [];
  const assigned = dispatch.teams?.length || dispatch.followers?.length || Object.keys(info.itsm_actions ?? {}).length ||
    rows.some(row => row.action_types?.some(type => actionTypes.dispatch.includes(type)));
  if (assigned) return dispatch;
  if (!mode.includes('only_notice')) {
    if (evaluation?.status === 'unmatched' || (dispatch.teams && dispatch.followers)) return { source: 'none' };
    return unknown;
  }
  // 仅凭某行 action_types 为空，不能确定分派是否接管了默认通知。
  const onlyAI = info.history_complete === true && rows.length > 0 &&
    rows.every(row => row.action_types?.length === 1 && row.action_types[0] === 'ai_analysis' &&
      !Object.keys(row.suppressed_actions ?? {}).length);
  return evaluation?.status === 'unmatched' || onlyAI ? strategy : unknown;
}

function analysisFor(info: IMatchedRuleInfo, scopes?: NoiseScope[]) {
  if (scopes?.includes('ai')) return 'blocked';
  const analysis = info.dispatch_result?.ai_analysis;
  if (analysis) return 'selected';
  if (analysis !== null) return 'unknown';
  return info.additional_tags?.some(tag => tag.key === 'is_ai_analyze' && tag.value === 'true') ? 'legacy' : 'default';
}

export const isEffective = (state: Effect) => state === 'active' || state === 'partial';

function mergeEffects(effects: Effect[]): Effect {
  if (effects.some(isEffective)) return effects.some(s => s === 'inactive' || s === 'partial') ? 'partial' : 'active';
  return effects.includes('unknown') ? 'unknown' : 'inactive';
}

/** 一条命中可同时解释多种处理方式。快照只提供配置，动作是否生效完全依赖本次命中证据。 */
function projectRow(mode: Mode, hit: MatchedRule, snapshot?: RuleSnapshot, rule?: Rule): RuleRow | undefined {
  const effects: Effect[] = [];
  const reasons: RuleRow['reasons'] = [];
  const directional = Object.entries(hit.suppressed_noise_scopes ?? {});
  for (const action of actionTypes[mode]) {
    if (hit.action_types?.includes(action)) effects.push('active');
    const reason = hit.suppressed_actions?.[action];
    if (reason && !(action === 'noise' && directional.length)) {
      reasons.push({ action, reason });
      effects.push('inactive');
    }
  }
  if (mode === 'noise') {
    if (hit.noise_scopes?.length) effects.push('active');
    for (const [scope, reason] of directional) {
      reasons.push({ action: scope as NoiseScope, reason });
      effects.push('inactive');
    }
  }
  const attributes = mode === 'dispatch' &&
    (typeof hit.attributes_selected === 'boolean' || !!rule?.severity || !!rule?.tags.length);
  if (attributes) {
    effects.push(hit.attributes_selected == null ? 'unknown' : hit.attributes_selected ? 'active' : 'inactive');
  }
  if (!effects.length) return;
  return { hit, snapshot, rule, attributes, reasons, state: mergeEffects(effects) };
}

function groupRows(mode: Mode, rows: RuleRow[], complete: boolean, hasResult: boolean): GovernanceCard {
  const byId = new Map<number, RuleGroupResult>();
  for (const row of rows) {
    const { group_id: id, group_name, priority, matched_at } = row.hit;
    let group = byId.get(id);
    if (!group) {
      group = { id, name: group_name ?? row.snapshot?.group_name, priority, matchedAt: matched_at, state: 'unknown', rows: [] };
      byId.set(id, group);
    }
    group.matchedAt ??= matched_at;
    group.priority ??= priority;
    group.name ??= group_name ?? row.snapshot?.group_name;
    group.rows.push(row);
  }
  const groups = [...byId.values()].sort((a, b) => (b.priority ?? -Infinity) - (a.priority ?? -Infinity));
  for (const group of groups) group.state = mergeEffects(group.rows.map(row => row.state));
  const canCount = complete && groups.every(group => group.state !== 'unknown');
  return {
    mode,
    groups,
    inactiveCount: canCount ? groups.filter(group => group.state === 'inactive').length : undefined,
    showDetails: hasResult || groups.some(group => isEffective(group.state)),
  };
}

export function buildGovernance(detail: Pick<AlarmDetail, 'extra_info' | 'severity'>) {
  const extra = detail.extra_info;
  const evaluation = extra?.dispatch_evaluation;
  const info = extra?.matched_rule_info ?? {};
  const status: EvaluationStatus = statuses.has(evaluation?.status) ? evaluation.status : 'unknown';
  const blocked = resolveNoiseScopes(info.dispatch_result);
  const scopes: NoiseScope[] | undefined = blocked === 'all' ? ['dispatch', 'ai'] : blocked;
  const rows: Record<Mode, RuleRow[]> = { dispatch: [], ai: [], noise: [] };
  const snapshots = new Map(Object.entries(info.rule_snaps ?? {}));
  const retained: Rule[] = [];
  const hits = info.matched_rules ?? [];
  let incomplete = info.history_complete === false || (info.history_complete == null && !!(hits.length || snapshots.size));
  const seen = new Set<number>();
  for (const hit of hits) {
    if (!Number.isInteger(hit?.rule_id) || !Number.isInteger(hit.group_id)) {
      incomplete = true;
      continue;
    }
    if (seen.has(hit.rule_id)) continue;
    seen.add(hit.rule_id);
    const snapshot = snapshots.get(String(hit.rule_id));
    const rule = snapshot && readSnapshot(snapshot, hit.rule_id);
    let projected = false;
    for (const mode of modes) {
      const row = projectRow(mode, hit, snapshot, rule);
      if (!row) continue;
      rows[mode].push(row);
      projected = true;
    }
    if (!projected) {
      if (rule) retained.push(rule);
      else incomplete = true;
    }
    snapshots.delete(String(hit.rule_id));
  }
  // 没有关联命中记录的历史快照可以查阅，但不能用来推导生效组、优先级或通知来源。
  for (const [id, snapshot] of snapshots) {
    if (snapshot && Number.isInteger(Number(id))) retained.push(readSnapshot(snapshot, Number(id)));
  }
  const processIds = Object.keys(info.itsm_actions ?? {}).map(Number).filter(Number.isSafeInteger);
  const analysis = analysisFor(info, scopes);
  const tags = info.additional_tags ?? [];
  // 历史属性的裁决行可能丢失，但最终级别和追加标签仍是独立保留的事实。
  const hasResult: Record<Mode, boolean> = {
    dispatch: processIds.length > 0 || !!info.severity || tags.some(tag => tag.key !== 'is_ai_analyze'),
    ai: analysis === 'selected',
    noise: !!scopes?.length,
  };
  const cards = modes.map(mode => groupRows(mode, rows[mode], info.history_complete === true && !incomplete, hasResult[mode]));
  const visibleCards = cards.filter(card => card.groups.length || card.showDetails);
  return {
    status,
    evaluatedAt: evaluation?.evaluated_at,
    incomplete,
    notification: notificationFor(evaluation, info, extra?.strategy?.notice, scopes),
    analysis,
    ai: info.dispatch_result?.ai_analysis,
    globalNoise: blocked === 'all',
    scopes,
    processIds,
    severity: detail.severity,
    adjusted: info.severity,
    tags,
    retained,
    cards,
    visibleCards,
    // 普通通知独立于 AI 与降噪。只有分派卡正文已展示选组结果时才省去顶部的通知区。
    showNotification: !cards.some(card => card.mode === 'dispatch' && card.showDetails),
    showAnalysis: !visibleCards.some(card => card.mode === 'ai') &&
      (status === 'matched' || (status === 'unknown' && analysis !== 'unknown')),
  };
}

export type GovernanceModel = ReturnType<typeof buildGovernance>;

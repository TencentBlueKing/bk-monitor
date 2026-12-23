import dayjs from 'dayjs';

import { actionLabels, reasonKeys } from '@/pages/alarm-governance/utils/matches';

import type { Effect, RuleGroupResult, RuleRow } from './model';
import type { Translate } from '@/pages/alarm-governance/typings';

export const effectLabels: Record<Effect, string> = {
  active: '生效', inactive: '未生效', partial: '部分生效', unknown: '状态未知',
};

export const groupTitle = (group: RuleGroupResult, t: Translate) => group.name || t('规则组 #{id}', { id: group.id });

export function ruleReasons(row: RuleRow, t: Translate) {
  return row.reasons.map(({ action, reason }) => {
    const name = action === 'ai' ? 'AI 分析' : action === 'dispatch' ? '告警分派' : actionLabels[action];
    const message = Object.hasOwn(reasonKeys, reason) ? t(reasonKeys[reason]) : reason;
    return { name: t(name), message };
  });
}

export function matchTime(seconds: number | undefined, timezone: string) {
  if (!Number.isFinite(seconds)) return '';
  const date = dayjs.unix(seconds);
  return date.isValid() ? date.tz(timezone).format('YYYY-MM-DD HH:mm:ss [UTC]Z') : '';
}

export function editorUrl(bizId: number, groupId: number) {
  return `${location.origin}${location.pathname}?bizId=${bizId}#/trace/alarm-governance/edit/${groupId}`;
}

import dayjs from 'dayjs';

import type { Effect, RuleGroupResult, RuleRow } from './model';
import type { ActionType, Translate } from '@/pages/alarm-governance/typings';

export const actionLabels: Record<ActionType, string> = {
  notice: '告警通知',
  itsm: '流程套餐',
  ai_analysis: 'AI 分析',
  noise: '标记为噪声',
};

const reasonKeys = {
  higher_priority_same_type: '更高优先级的同类动作已生效',
  higher_priority_ordinary: '更高优先级的非噪声动作已放行该方向',
  ordinary_at_same_priority: '同级非噪声动作优先',
  noise_won: '更高优先级的噪声已拦截该方向',
  strategy_only_notice: '策略仅使用默认通知，不参与分派方向裁决',
};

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

export function governanceUrl(bizId: number, path = '') {
  const prefix = globalThis.window?.__POWERED_BY_BK_WEWEB__ || location.hash.startsWith('#/trace/') ? '/trace' : '';
  return `${location.origin}${location.pathname}?bizId=${bizId}#${prefix}/alarm-governance${path}`;
}

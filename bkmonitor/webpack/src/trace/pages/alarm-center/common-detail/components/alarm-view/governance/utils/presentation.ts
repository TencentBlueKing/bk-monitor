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
import dayjs from 'dayjs';

import type { Effect, RuleGroupResult, RuleRow } from './model';
import type { ActionType, NoiseScope, Translate } from '@/pages/alarm-governance/typings';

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
  active: '生效',
  inactive: '未生效',
  partial: '部分生效',
  unknown: '状态未知',
};

export const groupTitle = (group: RuleGroupResult, t: Translate) => group.name || t('规则组 #{id}', { id: group.id });

export function governanceUrl(bizId: number, path = '') {
  const prefix = globalThis.window?.__POWERED_BY_BK_WEWEB__ || location.hash.startsWith('#/trace/') ? '/trace' : '';
  return `${location.origin}${location.pathname}?bizId=${bizId}#${prefix}/alarm-governance${path}`;
}

export function matchTime(seconds: number | undefined, timezone: string) {
  if (!Number.isFinite(seconds)) return '';
  const date = dayjs.unix(seconds);
  return date.isValid() ? date.tz(timezone).format('YYYY-MM-DD HH:mm:ss [UTC]Z') : '';
}

const reasonMessage = (reason: string, t: Translate) =>
  Object.hasOwn(reasonKeys, reason) ? t(reasonKeys[reason]) : reason;

/** 展开区配置项对应的判定来源：动作类型、降噪方向，或分派的级别和标签属性。 */
export type FieldKey = 'attributes' | ActionType | NoiseScope;

export type FieldState = { kind: 'muted'; message: string } | { kind: 'unknown' };

/**
 * 判断某个配置项在本次匹配中的生效情况
 * @description 只有命中记录明确给出未生效证据才置灰；缺少证据时仅属性项标记为未知，其余按正常展示。
 */
export function fieldState(row: RuleRow, key: FieldKey, t: Translate): FieldState | undefined {
  if (key === 'attributes') {
    if (!row.attributes) return;
    const selected = row.hit.attributes_selected;
    if (selected == null) return { kind: 'unknown' };
    return selected ? undefined : { kind: 'muted', message: t('未入选') };
  }
  const found = row.reasons.find(item => item.action === key);
  return found ? { kind: 'muted', message: reasonMessage(found.reason, t) } : undefined;
}

export function ruleReasons(row: RuleRow, t: Translate) {
  return row.reasons.map(({ action, reason }) => {
    const name = action === 'ai' ? 'AI 分析' : action === 'dispatch' ? '告警分派' : actionLabels[action];
    return { name: t(name), message: reasonMessage(reason, t) };
  });
}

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
import { isEqual } from 'lodash';

import { readRule, writeRule } from '@/pages/alarm-governance/transform';

import type { MatchedRule, RuleSnapshot } from '@/pages/alarm-center/typings/governance';
import type { ActionDTO, DispatchDTO, Rule, RuleGroup, SavedRuleDTO } from '@/pages/alarm-governance/typings';

export type Comparison = 'changed' | 'unchanged' | 'unknown';

export function compareRule(
  snapshot: RuleSnapshot | undefined,
  current: SavedRuleDTO,
  hit: MatchedRule,
  group: RuleGroup
): Comparison {
  if (hit.group_id !== group.id || (hit.priority != null && hit.priority !== group.priority)) return 'changed';
  const name = snapshot?.group_name ?? hit.group_name;
  if (name && name !== group.name) return 'changed';
  if (!snapshot) return 'unknown';

  const then = readSnapshot(snapshot, hit.rule_id);
  const now = readRule(current);
  if (then.unsupported || now.unsupported) return 'unknown';
  // 只比较配置字段，忽略动作执行进度、展示别名和动态分组的运行时展开结果。
  const comparable = (rule: Rule) => {
    const data = writeRule({ ...rule, omitDispatchConfig: false });
    data.additional_tags = data.additional_tags.map(({ key, value }) => ({ key, value }));
    return data;
  };
  const before = comparable(then);
  const after = comparable(now);
  const expanded = !snapshot.configured_conditions && now.conditions.some(item => item.field === 'dynamic_group');
  const incomplete =
    !before.conditions.length || (expanded && !then.conditions.some(item => item.field === 'dynamic_group'));
  if (incomplete) before.conditions = after.conditions;
  if (
    !Array.isArray(snapshot.actions) ||
    snapshot.actions.some(action => !action?.action_type) ||
    !Array.isArray(snapshot.user_groups) ||
    snapshot.is_enabled == null ||
    (then.noise && !then.noise.scopes.length)
  ) {
    return 'unknown';
  }
  // 旧快照未记载的属性不能拿编辑器默认值充当原配置。
  const missingAttributes = snapshot.alert_severity == null || !Array.isArray(snapshot.additional_tags);
  if (snapshot.alert_severity == null) before.alert_severity = after.alert_severity;
  if (!Array.isArray(snapshot.additional_tags)) before.additional_tags = after.additional_tags;
  if (snapshot.user_type && current.user_type && snapshot.user_type !== current.user_type) return 'changed';
  if (!isEqual(before, after)) return 'changed';
  return incomplete || missingAttributes ? 'unknown' : 'unchanged';
}

/** 将快照转换成只读规则，保留原始匹配条件。没有方向的旧标噪不能补成两个已配置的方向。 */
export function readSnapshot(snapshot: RuleSnapshot, ruleId: number): Rule {
  const actions: ActionDTO[] = [];
  const config: DispatchDTO = {};
  for (const action of Array.isArray(snapshot.actions) ? snapshot.actions : []) {
    if (!action?.action_type) continue;
    if (action.action_type === 'ai_analysis') {
      if (action.is_enabled === false) continue;
      const { alert_chat_ids, incident_chat_ids, user_groups } = action;
      config.ai_analysis = {
        ...(alert_chat_ids && { alert_chat_ids }),
        ...(incident_chat_ids && { incident_chat_ids }),
        ...(user_groups && { user_groups }),
      };
    } else if (action.action_type === 'noise') {
      if (action.is_enabled === false) continue;
      config.noise = true;
      config.noise_scopes = action.noise_scopes ?? [];
      config.noise_remark = action.remark;
    } else {
      actions.push(action);
    }
  }
  return readRule({
    ...snapshot,
    id: ruleId,
    conditions: snapshotConditions(snapshot),
    user_groups: Array.isArray(snapshot.user_groups) ? snapshot.user_groups : [],
    additional_tags: snapshot.additional_tags?.filter(tag => tag?.key && tag.value != null),
    actions,
    dispatch_config: config,
  });
}

/** 丢失任一条件后整个表达式都不可靠，尤其不能把残余的 OR 分支当作完整配置。 */
function snapshotConditions(snapshot: RuleSnapshot) {
  const conditions = snapshot.configured_conditions ?? snapshot.conditions;
  return Array.isArray(conditions) && conditions.every(item => item?.field && Array.isArray(item.value))
    ? conditions
    : undefined;
}

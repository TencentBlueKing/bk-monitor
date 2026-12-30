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
import { getAssignConditionKeys } from 'monitor-api/modules/assign';
import { retrieveAssignGroup, retrieveAssignRule } from 'monitor-api/modules/model';

import { type Comparison, compareRule } from '../utils/snapshot';
import { isDetailForbidden } from '@/pages/alarm-center/services/detail-error';
import { governanceReference, validRule } from '@/pages/alarm-governance/services/reference';
import { readGroup, readRule } from '@/pages/alarm-governance/transform';
import { canEdit } from '@/pages/alarm-governance/utils/rules';

import type { RuleRow } from '../utils/model';
import type {
  Access,
  AssignConditionKey,
  GroupDTO,
  Rule,
  RuleGroup,
  SavedRuleDTO,
} from '@/pages/alarm-governance/typings';

export type CurrentRule =
  | { comparison: Comparison; editable: boolean; group: RuleGroup; rule: Rule; state: 'ready' }
  | { state: 'forbidden' | 'loading' | 'not-found' | 'unavailable' };

/** 每次打开告警使用独立的请求作用域，不复用其他业务或配置编辑器的可变目录。 */
export function createDetailService(bizId: number, signal: AbortSignal) {
  const options = { needMessage: false, needBiz: false, reject403: true, signal };
  const groups = new Map<number, Promise<RuleGroup>>();
  const reference = governanceReference(bizId, signal);

  async function fetchGroup(id: number) {
    const data: GroupDTO = await retrieveAssignGroup(id, { bk_biz_id: bizId }, options);
    if (data?.id !== id || (data.bk_biz_id !== bizId && data.bk_biz_id !== 0) || !data.name) {
      throw new Error('Invalid group');
    }
    return readGroup(data);
  }

  return {
    ...reference,
    async fields() {
      const data: AssignConditionKey[] = await getAssignConditionKeys({ bk_biz_id: bizId }, options);
      return new Map(data.map(item => [item.key, item.display_key]));
    },
    async current(row: RuleRow, access: Access): Promise<CurrentRule> {
      if (!access?.view) return { state: 'forbidden' };
      const id = row.hit.rule_id;
      try {
        const data: SavedRuleDTO = await retrieveAssignRule(id, { bk_biz_id: bizId }, options);
        if (
          signal.aborted ||
          data?.id !== id ||
          !Number.isSafeInteger(data.assign_group_id) ||
          data.assign_group_id <= 0 ||
          !validRule(data, [data.assign_group_id], bizId)
        ) {
          return { state: 'unavailable' };
        }
        // 规则换组后以当前归属查组。并发查看同一组只请求一次，失败时允许下次重试。
        const groupId = data.assign_group_id;
        if (!groups.has(groupId)) {
          groups.set(
            groupId,
            fetchGroup(groupId).catch(error => {
              groups.delete(groupId);
              throw error;
            })
          );
        }
        const group = await groups.get(groupId);
        if (group.bizId !== data.bk_biz_id) return { state: 'unavailable' };
        return {
          state: 'ready',
          rule: readRule(data),
          group,
          comparison: compareRule(row.snapshot, data, row.hit, group),
          editable: access.manage && canEdit(group, bizId),
        };
      } catch (error) {
        if (isDetailForbidden(error)) return { state: 'forbidden' };
        // 404 可能表示规则已删除或业务归属不匹配，不能断言已删除；404/410 同参数重复请求结果不变，不再提供重试。
        const status = typeof error === 'object' && error && 'status' in error ? error.status : undefined;
        if (status === 404 || status === 410) return { state: 'not-found' };
        return { state: 'unavailable' };
      }
    },
  };
}

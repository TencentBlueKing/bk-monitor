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
import { batchUpdateV2, matchDebugV2 } from 'monitor-api/modules/assign';
import { checkAllowedByActionIds } from 'monitor-api/modules/iam';
import {
  createAssignGroup,
  destroyAssignGroup,
  listActionConfig,
  listAssignGroup,
  listAssignRule,
  listUserGroup,
  listUsersUser,
  retrieveAssignGroup,
} from 'monitor-api/modules/model';

import { readGroup, readMatches, readRule, writeDraft } from '../transform';
import { useMatchRuleFields } from '@/hooks/use-match-rule-fields';

import type { Translate } from '../typings';
import type { DebugGroupDTO, GroupDTO, SavedRuleDTO } from '../typings/api';
import type { GovernanceSource } from './source';

export function realSource(bizId: number, t: Translate, signal: AbortSignal): GovernanceSource {
  const context = { bk_biz_id: bizId };
  const options = { needMessage: false, needBiz: false, reject403: true, signal };

  return {
    mock: false,
    createFields: () => useMatchRuleFields(bizId),
    async permissions() {
      const rows: { action_id: string; is_allowed: boolean }[] = await checkAllowedByActionIds(
        {
          ...context,
          action_ids: ['view_rule_v2', 'manage_rule_v2', 'view_notify_team_v2'],
        },
        options
      );
      const allowed = (id: string) => rows.some(row => row.action_id === id && row.is_allowed === true);
      return {
        view: allowed('view_rule_v2'),
        manage: allowed('manage_rule_v2'),
        teams: allowed('view_notify_team_v2'),
      };
    },
    async groups() {
      const data: GroupDTO[] = await listAssignGroup({ ...context }, options);
      return data.map(readGroup);
    },
    async group(id) {
      const group: GroupDTO = await retrieveAssignGroup(id, { ...context }, options);
      // 组详情会成为下一次写入的基线，不能像列表展示那样用空对象补齐缺失的 settings。
      if (!group?.settings || typeof group.settings !== 'object' || Array.isArray(group.settings)) {
        throw new Error(t('规则组设置不完整，请重新加载'));
      }
      return readGroup(group);
    },
    async rules(ids) {
      if (!ids.length) return [];
      if (ids.some(id => !Number.isSafeInteger(id) || id <= 0)) throw new Error(t('规则组归属不一致'));
      const filter = ids.length === 1 ? { assign_group_id: ids[0] } : { assign_group_ids: JSON.stringify(ids) };
      // 保留响应外层检查 _meta，避免把某一页当作整组交给 A6-v2，误删其余页的规则。
      const response: { _meta?: unknown; data: SavedRuleDTO[]; result?: boolean } = await listAssignRule(
        { ...context, ...filter },
        { ...options, needRes: true }
      );
      if (
        response?.result === false ||
        !Array.isArray(response?.data) ||
        response._meta ||
        response.data.some(row => !validRule(row, ids, bizId)) ||
        new Set(response.data.map(row => row.id)).size !== response.data.length
      ) {
        throw new Error(t('原始规则不完整，请重新加载'));
      }
      return response.data.map(row => readRule(row));
    },
    async lookups(teams) {
      const [groups, actions] = await Promise.all([
        teams ? listUserGroup({ ...context }, options) : Promise.resolve([]),
        listActionConfig({ ...context, with_advance_fields: 'no' }, options),
      ]);
      return {
        teams: groups.map(({ id, name }) => ({ id, name })),
        processes: actions
          .filter(item => ['itsm', 'itsmv4'].includes(item.plugin_type))
          .map(({ id, name, is_enabled }) => ({ id, name, disabled: is_enabled === false })),
      };
    },
    async users(keyword, limit) {
      const data = await listUsersUser(
        {
          ...context,
          app_code: 'bk-magicbox',
          page: 1,
          page_size: limit,
          fuzzy_lookups: keyword,
        },
        options
      );
      return {
        count: data.count,
        list: data.results.map(item => ({ id: item.username, name: item.display_name || item.username })),
      };
    },
    async create(group) {
      return readGroup(
        await createAssignGroup(
          {
            ...context,
            name: group.name.trim(),
            priority: group.priority,
            settings: group.settings,
          },
          options
        )
      );
    },
    async destroy(id) {
      await destroyAssignGroup(id, { ...context }, options);
    },
    async debug([start, end], draft) {
      // 不传草稿时按已保存配置调试。传入空规则数组会模拟清空目标组，两者必须区分。
      const groups: DebugGroupDTO[] = await matchDebugV2(
        {
          ...(draft ? writeDraft(draft) : context),
          start_time: start,
          end_time: end,
          max_alert_count: 1000,
        },
        options
      );
      if (!Array.isArray(groups)) throw new Error(t('调试结果不可用'));
      return readMatches(groups, draft);
    },
    save: body => batchUpdateV2(body, options),
  };
}

// A2 是整组写入的底稿。缺失必需数组、错误归属或重复 ID 均不能解释为可提交的空数据。
function validRule(row: SavedRuleDTO, ids: number[], bizId: number) {
  return (
    row &&
    Number.isSafeInteger(row.id) &&
    row.id > 0 &&
    ids.includes(row.assign_group_id) &&
    (row.bk_biz_id === bizId || row.bk_biz_id === 0) &&
    Array.isArray(row.actions) &&
    Array.isArray(row.user_groups) &&
    Array.isArray(row.conditions) &&
    row.conditions.every(item => typeof item?.field === 'string' && Array.isArray(item.value)) &&
    row.dispatch_config !== null
  );
}

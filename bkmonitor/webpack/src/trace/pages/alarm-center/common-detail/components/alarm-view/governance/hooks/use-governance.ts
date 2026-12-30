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
import { type InjectionKey, computed, inject, onScopeDispose, shallowReactive, shallowRef, watch } from 'vue';

import { type RuleRow, buildGovernance, isEffective } from '../utils/model';
import { type CurrentRule, createDetailService } from '../services/service';

import type { AlarmDetail } from '@/pages/alarm-center/typings/detail';
import type { Access, Rule, Translate } from '@/pages/alarm-governance/typings';

export const governanceKey: InjectionKey<ReturnType<typeof useGovernance>> = Symbol('alarm-detail-governance');
export const useDetailGovernance = () => inject(governanceKey);

export function useGovernance(props: { detail: AlarmDetail }, t: Translate, shared: boolean) {
  const model = computed(() => buildGovernance(props.detail));
  const access = shallowRef<Access>();
  const accessError = shallowRef(false);
  const current = shallowReactive(new Map<number, CurrentRule>());
  const names = shallowReactive({
    teams: new Map<number, string>(),
    processes: new Map<number, string>(),
    fields: new Map<string, string>(),
  });
  let source: ReturnType<typeof createDetailService>;
  let controller: AbortController;
  const requested = new Set<string>();

  const loadNames = (rules: Rule[]) => {
    const { notification, processIds, ai } = model.value;
    const { signal } = controller;
    const teams =
      notification.teams?.length ||
      notification.followers?.length ||
      ai?.user_groups?.length ||
      rules.some(
        rule => rule.teams.length || rule.notice?.upgrade?.teams.length || rule.ai?.legacy?.user_groups?.length
      );
    const processes = processIds.length || rules.some(rule => rule.process);
    // 字典分别加载，一次失败不影响其余字典，也不影响建档结果。比较新配置时只补查未加载的类型。
    if (teams && access.value.teams && !requested.has('teams')) {
      requested.add('teams');
      source
        .teams()
        .then(items => {
          if (!signal.aborted) names.teams = new Map(items.map(item => [item.id, item.name]));
        })
        .catch(() => undefined);
    }
    if (processes && !requested.has('processes')) {
      requested.add('processes');
      source
        .processes()
        .then(items => {
          if (!signal.aborted)
            names.processes = new Map(items.map(item => [item.id, item.name + (item.disabled ? t('（已停用）') : '')]));
        })
        .catch(() => undefined);
    }
    if (access.value.view && rules.some(rule => rule.conditions.length) && !requested.has('fields')) {
      requested.add('fields');
      source
        .fields()
        .then(fields => {
          if (!signal.aborted) names.fields = fields;
        })
        .catch(() => undefined);
    }
  };

  const start = async () => {
    controller?.abort();
    current.clear();
    requested.clear();
    access.value = undefined;
    accessError.value = false;
    names.teams = new Map();
    names.processes = new Map();
    names.fields = new Map();
    const { bk_biz_id: bizId, id } = props.detail;
    const { cards, retained, notification, ai, processIds } = model.value;
    // 分享态仅显示详情本身授权的数据，不从规则管理接口补查。
    if (shared || !Number.isSafeInteger(bizId) || !bizId || !id) return;
    const rows = cards.flatMap(card => card.groups.flatMap(group => group.rows));
    if (
      !rows.length &&
      !retained.length &&
      !processIds.length &&
      !ai?.user_groups?.length &&
      !notification.teams?.length &&
      !notification.followers?.length
    )
      return;
    controller = new AbortController();
    const { signal } = controller;
    source = createDetailService(bizId, signal);
    try {
      const permissions = await source.permissions();
      if (signal.aborted) return;
      access.value = permissions;
      loadNames([...retained, ...rows.flatMap(row => (row.rule ? [row.rule] : []))]);
      if (permissions.view) compareVisibleRules();
    } catch {
      if (!signal.aborted) accessError.value = true;
    }
  };

  const compare = async (row: RuleRow) => {
    if (!access.value?.view) return;
    const id = row.hit.rule_id;
    const previous = current.get(id);
    if (previous?.state === 'ready') return previous;
    if (previous && previous.state !== 'unavailable') return;
    const { signal } = controller;
    current.set(id, { state: 'loading' });
    const result = await source.current(row, access.value);
    if (signal.aborted) return;
    current.set(id, result);
    if (result.state === 'ready') {
      loadNames([result.rule]);
      return result;
    }
  };

  const compareVisibleRules = () => {
    const rows = new Map<number, RuleRow>();
    for (const card of model.value.cards) {
      for (const group of card.groups) {
        if (!isEffective(group.state)) continue;
        for (const row of group.rows) {
          if (isEffective(row.state)) rows.set(row.hit.rule_id, row);
        }
      }
    }
    for (const row of rows.values()) {
      compare(row);
    }
  };

  watch(() => props.detail, start, { immediate: true });
  onScopeDispose(() => controller?.abort());
  const bizId = computed(() => props.detail.bk_biz_id);
  return { model, bizId, access, accessError, names, current, compare, retry: start };
}

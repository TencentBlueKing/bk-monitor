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
import { computed, shallowRef } from 'vue';

import { defineStore } from 'pinia';

import { realSource } from '../services/real';
import { type Access, type GovernanceSource, type MatchFields, catalog, errorText } from '../services/source';
import { canEdit } from '../utils/rules';

import type { SaveContext } from '../services/save';
import type { Catalog, Lookups, RuleGroup, Translate } from '../typings';

const emptyAccess = (): Access => ({ view: false, manage: false, teams: false });

export const useGovernanceStore = defineStore('alarm-governance', () => {
  const bizId = shallowRef<number>();
  const source = shallowRef<GovernanceSource>();
  const access = shallowRef<Access>(emptyAccess());
  const data = shallowRef<Catalog>({ groups: [], rules: [] });
  const lookups = shallowRef<Lookups>({ teams: [], processes: [] });
  const fields = shallowRef<MatchFields>();
  const mockScenario = shallowRef('');
  const loading = shallowRef(true);
  const refreshing = shallowRef(false);
  const error = shallowRef('');
  const lookupError = shallowRef('');
  const fieldError = shallowRef('');
  const filter = shallowRef({ group: 0, search: '', mode: '', status: '' });
  const groupMap = computed(() => new Map(data.value.groups.map(group => [group.id, group])));
  const teams = computed(() => new Map(lookups.value.teams.map(team => [team.id, team.name])));
  const processes = computed(() => new Map(lookups.value.processes.map(item => [item.id, item.name])));
  // 同一空间的所有规则共享索引，搜索和标签回显无需为每行遍历完整候选列表。
  const fieldMap = computed(() => new Map((fields.value?.fields.value ?? []).map(field => [field.name, field])));
  const valueNames = computed(() => {
    const names = new Map<string, Map<string, string>>();
    for (const [key, items] of fields.value?.valueMap.value ?? []) {
      names.set(key, new Map(items.map(item => [String(item.id), String(item.name ?? item.id)])));
    }
    return names;
  });
  const supportsR2 = computed(() => !data.value.groups.length || data.value.groups.some(group => group.version === 2));
  const editable = (group: RuleGroup) => access.value.manage && canEdit(group, bizId.value);

  let controller: AbortController;
  let sequence = 0;
  let translate: Translate;

  // 保存可能跨越多次请求。固定发起时的数据源和取消信号，切换空间后旧任务不能继续写入。
  function saveContext(): SaveContext {
    const current = source.value;
    const signal = controller.signal;
    return {
      source: current,
      bizId: bizId.value,
      groups: data.value.groups,
      t: translate,
      active: () => current === source.value && access.value.manage && !signal.aborted,
    };
  }

  async function refresh() {
    // 同一空间的刷新也可能乱序返回，只有最后一次请求可以更新列表、错误和加载状态。
    const request = ++sequence;
    refreshing.value = true;
    error.value = '';
    try {
      const next = await catalog(source.value);
      if (request !== sequence) return false;
      data.value = next;
      if (filter.value.group && !groupMap.value.has(filter.value.group)) filter.value = { ...filter.value, group: 0 };
      return true;
    } catch (e) {
      if (request === sequence) error.value = errorText(e, translate('规则加载失败'));
      return false;
    } finally {
      if (request === sequence) refreshing.value = false;
    }
  }

  async function loadLookups() {
    const current = source.value;
    lookupError.value = '';
    try {
      const list = await current.lookups(access.value.teams);
      if (current === source.value) lookups.value = list;
    } catch (e) {
      if (current === source.value) lookupError.value = errorText(e, translate('告警组或流程加载失败'));
    }
  }

  async function loadFields() {
    const current = source.value;
    if (!current) return;
    const next = current.createFields();
    fields.value = next;
    fieldError.value = '';
    try {
      await next.fetchAllData();
    } catch (e) {
      if (fields.value === next) fieldError.value = errorText(e, translate('匹配字段加载失败'));
    }
  }

  function stop() {
    controller?.abort();
    sequence++;
    source.value = undefined;
    access.value = emptyAccess();
  }

  async function start(id: number, scenario: string, t: Translate, readonly: boolean) {
    stop();
    const current = new AbortController();
    controller = current;
    translate = t;
    const nextScenario = process.env.NODE_ENV === 'development' ? scenario || 'demo' : '';
    if (id !== bizId.value || nextScenario !== mockScenario.value) {
      filter.value = { group: 0, search: '', mode: '', status: '' };
    }
    mockScenario.value = nextScenario;
    bizId.value = id;
    loading.value = true;
    refreshing.value = false;
    error.value = '';
    fieldError.value = '';
    lookupError.value = '';
    access.value = emptyAccess();
    data.value = { groups: [], rules: [] };
    lookups.value = { teams: [], processes: [] };
    fields.value = undefined;
    try {
      if (!Number.isSafeInteger(id) || id === 0 || id === -1) throw new Error(t('业务空间尚未解析，暂时无法加载规则'));
      // 联调前开发构建只允许切换模拟场景。参数缺失、无效或加载失败都不能改走真实接口。
      const next =
        process.env.NODE_ENV === 'development'
          ? (await import('../mock/source')).mockSource(id, nextScenario, t)
          : realSource(id, t, current.signal);
      if (current.signal.aborted) return;
      source.value = next;
      const perms = await next.permissions();
      if (current.signal.aborted) return;
      access.value = { ...perms, manage: !readonly && perms.view && perms.manage };
      if (!perms.view) return;
      // 候选数据只用于选择和名称回显，加载失败时列表仍可展示原始 ID，并单独重试候选请求。
      void loadLookups();
      void loadFields();
      await refresh();
    } catch (e) {
      if (!current.signal.aborted) error.value = errorText(e, t('规则加载失败'));
    } finally {
      if (!current.signal.aborted) loading.value = false;
    }
  }

  return {
    source,
    mockScenario,
    bizId,
    data,
    access,
    groupMap,
    teams,
    processes,
    lookups,
    filter,
    fields,
    fieldMap,
    valueNames,
    loading,
    refreshing,
    error,
    lookupError,
    fieldError,
    supportsR2,
    editable,
    saveContext,
    start,
    stop,
    refresh,
    loadFields,
    loadLookups,
  };
});

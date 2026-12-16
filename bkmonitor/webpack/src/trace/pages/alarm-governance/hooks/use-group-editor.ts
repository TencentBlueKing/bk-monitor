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
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { cloneDeep, isEqual } from 'lodash';
import { useI18n } from 'vue-i18n';

import { errorText, readGroupData } from '../services/source';
import { useGovernanceStore } from '../store/governance';
import { cloneRule, newRule } from '../transform';
import {
  type GroupErrors,
  type RuleCellErrors,
  groupErrors,
  nextPriority,
  retainFieldErrors,
  ruleErrors,
  validateChange,
} from '../utils/rules';

import type { RowOperation } from '../components/rule-table';
import type { ChangeSet, GroupData, Rule, RuleGroup } from '../typings';
import type { Workflow } from './use-workflow';

/** 管理当前组的本地草稿和逐行撤销。单行编辑与批改先合入草稿，提交时再交给公共保存流程。 */
export function useGroupEditor(id: number | undefined, flow: Workflow) {
  const { t } = useI18n();
  const store = useGovernanceStore();
  const loading = shallowRef(true);
  const error = shallowRef('');
  const base = shallowRef<GroupData>();
  const group = shallowRef<RuleGroup>();
  const rows = shallowRef<Rule[]>([]);
  const selected = shallowRef<string[]>([]);
  const removed = shallowRef<string[]>([]);
  const submitted = shallowRef(false);
  // 已保存的行删除后仍留在表格里供撤销，但不再参与校验、调试和保存。
  const draftRows = computed(() => {
    const deleted = new Set(removed.value);
    return rows.value.filter(row => !deleted.has(row.key));
  });
  const fields = computed<GroupErrors>(() =>
    submitted.value
      ? {
          ...flow.fieldErrors.value?.group,
          ...groupErrors(group.value, store.data.groups, base.value.group, t, draftRows.value.length),
        }
      : {}
  );
  const rowErrors = computed(() => {
    const errors = new Map<string, RuleCellErrors>();
    if (submitted.value) {
      // 以草稿 key 关联错误，插入、删除、撤销以及分段渲染均不依赖可见行号。
      for (const row of draftRows.value) {
        const { conditions, enabled, ...rest } = {
          ...flow.fieldErrors.value?.rows.get(row.key),
          ...ruleErrors(row, t),
        };
        const actions = Object.values(rest).join(' · ');
        if (conditions || actions || enabled) errors.set(row.key, { conditions, actions, enabled });
      }
    }
    return errors;
  });
  // base 用于和后端核对整组，originals 用于单行撤销，后者还包含新增、克隆时的初始值。
  const originals = new Map<string, Rule>();
  let alive = true;
  const checked = computed(() => rows.value.filter(row => selected.value.includes(row.key)));
  const undoable = computed(() =>
    rows.value
      .filter(row => removed.value.includes(row.key) || !isEqual(originals.get(row.key), row))
      .map(row => row.key)
  );
  // 新建页自动放入一条空规则。保留初始行且未编辑时，直接离开无需提示丢弃草稿。
  const changed = computed(
    () =>
      base.value &&
      (!isEqual(base.value.group, group.value) ||
        !!removed.value.length ||
        (!isEqual(base.value.rules, rows.value) &&
          (!!id ||
            !!base.value.group.id ||
            rows.value.length !== 1 ||
            !isEqual(rows.value[0], originals.get(rows.value[0].key)) ||
            originals.size !== 1)))
  );
  watch(changed, value => {
    flow.groupDirty.value = !!value;
  });
  onBeforeUnmount(() => {
    alive = false;
    flow.groupDirty.value = false;
  });

  async function load() {
    loading.value = true;
    error.value = '';
    submitted.value = false;
    try {
      if (id !== undefined) {
        if (!Number.isSafeInteger(id) || !store.groupMap.has(id)) throw new Error(t('规则组不存在或无权限'));
        const saved = await readGroupData(store.source, id, t);
        if (!alive) return;
        if (!store.editable(saved.group)) throw new Error(t('当前规则组不可编辑或不支持 R2'));
        base.value = saved;
      } else {
        if (!store.supportsR2) throw new Error(t('当前环境不支持 R2，已禁用新版编辑与调试'));
        base.value = {
          group: {
            name: '',
            priority: nextPriority(store.data.groups),
            settings: {},
            bizId: store.bizId,
            editable: true,
          },
          rules: [],
        };
      }
      group.value = cloneDeep(base.value.group);
      rows.value = id ? cloneDeep(base.value.rules) : [newRule()];
      originals.clear();
      for (const row of rows.value) originals.set(row.key, cloneDeep(row));
    } catch (e) {
      if (alive) error.value = errorText(e, t('规则加载失败'));
    } finally {
      if (alive) loading.value = false;
    }
  }

  function clearError() {
    flow.error.value = '';
  }

  function editGroup(fields: Partial<RuleGroup>) {
    clearError();
    const feedback = flow.fieldErrors.value;
    if (feedback) {
      const remaining = { ...feedback.group };
      if ('name' in fields) delete remaining.name;
      if ('priority' in fields) delete remaining.priority;
      flow.fieldErrors.value = { ...feedback, group: remaining };
    }
    group.value = { ...group.value, ...fields };
  }

  function update(updates: Rule[]) {
    clearError();
    const patch = new Map(updates.map(row => [row.key, row]));
    const feedback = flow.fieldErrors.value;
    if (feedback) {
      const remaining = new Map(feedback.rows);
      for (const row of rows.value) {
        if (remaining.has(row.key) && patch.has(row.key)) {
          remaining.set(row.key, retainFieldErrors(remaining.get(row.key), row, patch.get(row.key)));
        }
      }
      flow.fieldErrors.value = { ...feedback, rows: remaining };
    }
    rows.value = rows.value.map(row => patch.get(row.key) ?? row);
  }

  function insert(newRows: Rule[], at = rows.value.length) {
    clearError();
    for (const row of newRows) originals.set(row.key, cloneDeep(row));
    const next = rows.value.slice();
    next.splice(at, 0, ...newRows);
    rows.value = next;
  }

  function cloneSelected() {
    insert(checked.value.map(cloneRule));
    selected.value = [];
  }

  function operate(action: RowOperation, row: Rule) {
    clearError();
    const index = rows.value.findIndex(item => item.key === row.key);
    if (index < 0) return;
    switch (action) {
      case 'toggle':
        update([{ ...row, enabled: !row.enabled }]);
        break;
      case 'clone':
        insert([cloneRule(row)], index + 1);
        break;
      case 'insert':
        insert([newRule(group.value.id)], index + 1);
        break;
      case 'remove':
        selected.value = selected.value.filter(key => key !== row.key);
        if (row.id) removed.value = [...removed.value, row.key];
        else {
          rows.value = rows.value.filter(item => item.key !== row.key);
          originals.delete(row.key);
        }
        break;
      case 'undo':
        // 撤销删除先恢复删除前的编辑内容，再次撤销才还原行的初始值。
        if (removed.value.includes(row.key)) removed.value = removed.value.filter(key => key !== row.key);
        else update([cloneDeep(originals.get(row.key))]);
        break;
    }
  }

  function submit(debug: boolean) {
    clearError();
    flow.fieldErrors.value = undefined;
    submitted.value = true;
    if (fields.value.name || fields.value.priority) return { basic: true };
    if (fields.value.rules || rowErrors.value.size) return { rowKey: rowErrors.value.keys().next().value };
    const change: ChangeSet = {
      base: base.value,
      draft: { group: group.value, rules: draftRows.value },
      deleted: rows.value.filter(row => removed.value.includes(row.key)).map(row => row.id),
    };
    const issue = validateChange(change, store.bizId, store.data.groups, t);
    flow.error.value = issue;
    if (issue) return;
    if (debug) {
      // 手动调试只读本次草稿快照，不创建待确认的保存任务。
      flow.results.value = { draft: cloneDeep(change.draft), focus: group.value.id ?? null };
      return;
    }
    flow.requestSave([change], created => {
      // A3 是独立写入。即使下一步失败，也要把本地草稿绑定到已创建的空组。
      if (base.value.group.id || !alive) return;
      base.value = { group: created, rules: [] };
      group.value = { ...created, name: group.value.name, priority: group.value.priority };
      rows.value = rows.value.map(row => ({ ...row, groupId: created.id }));
    });
  }

  void load();
  return {
    group,
    rows,
    selected,
    checked,
    removed,
    undoable,
    changed,
    fields,
    rowErrors,
    loading,
    error,
    load,
    editGroup,
    update,
    insert,
    cloneSelected,
    operate,
    submit,
  };
}

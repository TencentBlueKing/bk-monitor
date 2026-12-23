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
import { groupErrors, nextPriority, retainFieldErrors, ruleErrors, validateChange } from '../utils/rules';

import type {
  ChangeSet,
  GroupData,
  GroupErrors,
  RowOperation,
  Rule,
  RuleCellErrors,
  RuleGroup,
  SaveEntry,
  Workflow,
} from '../typings';

/**
 * 管理当前规则组的本地草稿与逐行撤销
 * @description 单行编辑与批量修改先合入草稿，提交时再交给公共保存流程；维护基线、组信息、表格行与错误反馈，
 * 新建页会自动放入一条空规则，卸载时同步清理脏标记
 * @param {number} [id] - 规则组标识，省略时表示新建
 * @param {Workflow} flow - 公共工作流实例，用于传递脏标记、字段错误与保存请求
 * @returns 编辑器状态引用与行操作方法
 */
export function useGroupEditor(id: number | undefined, flow: Workflow) {
  const { t } = useI18n();
  const store = useGovernanceStore();
  /** 草稿加载状态 */
  const loading = shallowRef(true);
  /** 草稿加载错误信息 */
  const error = shallowRef('');
  /** 与服务端核对用的整组基线 */
  const base = shallowRef<GroupData>();
  /** 当前编辑的规则组信息 */
  const group = shallowRef<RuleGroup>();
  /** 表格中的全部行，含已标记删除的行 */
  const rows = shallowRef<Rule[]>([]);
  /** 当前勾选的行键 */
  const selected = shallowRef<string[]>([]);
  /** 已标记删除但仍可撤销的行键 */
  const removed = shallowRef<string[]>([]);
  /** 是否已发起过提交，用于控制错误展示 */
  const submitted = shallowRef(false);
  /** 保存二次确认框是否打开 */
  const confirming = shallowRef(false);
  /** 已通过校验、等待二次确认的变更集，草稿再修改或取消确认后失效 */
  let pendingChange: ChangeSet | undefined;
  // 已保存的行删除后仍留在表格里供撤销，但不再参与校验、调试和保存。
  /** 参与校验、调试和保存的有效草稿行 */
  const draftRows = computed(() => {
    const deleted = new Set(removed.value);
    return rows.value.filter(row => !deleted.has(row.key));
  });
  /** 组级字段错误，合并服务端反馈与本地校验结果 */
  const fields = computed<GroupErrors>(() =>
    submitted.value
      ? {
          ...flow.fieldErrors.value?.group,
          ...groupErrors(group.value, store.data.groups, base.value.group, t, draftRows.value.length),
        }
      : {}
  );
  /** 按行键索引的行内错误 */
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
  /** 各行初始内容快照，用于逐行撤销 */
  const originals = new Map<string, Rule>();
  /** 当前编辑器是否仍然挂载 */
  let alive = true;
  /** 当前勾选的规则行 */
  const checked = computed(() => rows.value.filter(row => selected.value.includes(row.key)));
  /** 可撤销的行键，包含已删除或与初始值不一致的行 */
  const undoable = computed(() =>
    rows.value
      .filter(row => removed.value.includes(row.key) || !isEqual(originals.get(row.key), row))
      .map(row => row.key)
  );
  // 新建页自动放入一条空规则。保留初始行且未编辑时，直接离开无需提示丢弃草稿。
  /** 本地草稿是否相对基线发生有效改动 */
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

  /**
   * 加载当前组的编辑草稿
   * @description 已有组回读后校验编辑权限。空目录允许初始化首组草稿，真实组的 R2 能力在建组响应返回后校验。
   */
  async function load() {
    loading.value = true;
    error.value = '';
    submitted.value = false;
    confirming.value = false;
    pendingChange = undefined;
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

  /**
   * @description 清除工作流上的全局错误提示
   */
  function clearError() {
    flow.error.value = '';
    // 草稿一旦变化，待确认的变更集即已过期
    confirming.value = false;
    pendingChange = undefined;
  }

  /**
   * 更新规则组字段
   * @description 合并局部字段并清除全局错误，同时移除名称、优先级字段的旧错误反馈
   * @param {Partial<RuleGroup>} fields - 待更新的组字段
   */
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

  /**
   * 按行键合入规则更新
   * @description 保留未涉及行的字段错误，并按更新前后的内容裁剪失效反馈
   * @param {Rule[]} updates - 待合入的规则行
   */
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

  /**
   * 在指定位置插入新规则行
   * @description 同时记录新增行的初始快照，供后续撤销使用
   * @param {Rule[]} newRows - 待插入的规则行
   * @param {number} [at] - 插入位置，默认追加到末尾
   */
  function insert(newRows: Rule[], at = rows.value.length) {
    clearError();
    for (const row of newRows) originals.set(row.key, cloneDeep(row));
    const next = rows.value.slice();
    next.splice(at, 0, ...newRows);
    rows.value = next;
  }

  /**
   * 克隆当前勾选的规则行
   * @description 追加插入克隆行并清空勾选状态
   */
  function cloneSelected() {
    insert(checked.value.map(cloneRule));
    selected.value = [];
  }

  /**
   * 执行表格行操作
   * @description 按操作类型处理启停、克隆、插入、删除与撤销；已保存行的删除先标记以支持撤销，未保存行则直接移除
   * @param {RowOperation} action - 行操作类型
   * @param {Rule} row - 操作目标行
   */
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

  /**
   * 建组成功后把本地草稿绑定到已创建的规则组
   * @description A3 是独立写入。即使下一步失败，也要把本地草稿绑定到已创建的空组。
   * @param {RuleGroup} created - 建组接口返回的规则组
   */
  function bindCreated(created: RuleGroup) {
    if (base.value.group.id || !alive) return;
    base.value = { group: created, rules: [] };
    group.value = { ...created, name: group.value.name, priority: group.value.priority };
    rows.value = rows.value.map(row => ({ ...row, groupId: created.id }));
  }

  /**
   * 提交本地草稿
   * @description 先展示并定位校验错误，校验通过后组装变更集；调试模式只读草稿快照，保存模式先打开二次确认，确认后再交给公共直接写入流程
   * @param {boolean} debug - 是否仅打开调试结果
   * @returns 校验未通过时的定位信息，通过时无返回值
   */
  function submit(debug: boolean) {
    clearError();
    flow.fieldErrors.value = undefined;
    submitted.value = true;
    if (fields.value.name || fields.value.priority) return { basic: true };
    if (fields.value.rules || rowErrors.value.size) return { rowKey: rowErrors.value.keys().next().value };
    /** 本次提交的整组变更集 */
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
    pendingChange = change;
    confirming.value = true;
  }

  /**
   * 确认保存待确认的变更集
   * @description 关闭确认框后直接写入并回读核验，返回写入条目供配置页定位接口字段错误
   * @returns {Promise<SaveEntry | undefined>} 本次写入条目，未发起写入时为 undefined
   */
  async function confirmSave() {
    const change = pendingChange;
    confirming.value = false;
    pendingChange = undefined;
    if (!change) return;
    return flow.requestSaveDirect([change], bindCreated);
  }

  /**
   * 取消保存二次确认
   * @description 关闭确认框并丢弃待确认变更集，本地草稿保持不变
   */
  function cancelSave() {
    confirming.value = false;
    pendingChange = undefined;
  }

  void load();
  return {
    /** 当前编辑的规则组信息 */
    group,
    /** 表格中的全部行，含已标记删除的行 */
    rows,
    /** 当前勾选的行键 */
    selected,
    /** 当前勾选的规则行 */
    checked,
    /** 已标记删除但仍可撤销的行键 */
    removed,
    /** 可撤销的行键 */
    undoable,
    /** 本地草稿是否相对基线发生有效改动 */
    changed,
    /** 组级字段错误 */
    fields,
    /** 按行键索引的行内错误 */
    rowErrors,
    /** 草稿加载状态 */
    loading,
    /** 草稿加载错误信息 */
    error,
    /** 加载当前组的编辑草稿 */
    load,
    /** 更新规则组字段 */
    editGroup,
    /** 按行键合入规则更新 */
    update,
    /** 在指定位置插入新规则行 */
    insert,
    /** 克隆当前勾选的规则行 */
    cloneSelected,
    /** 执行表格行操作 */
    operate,
    /** 提交本地草稿 */
    submit,
    /** 保存二次确认框是否打开 */
    confirming,
    /** 确认保存待确认的变更集 */
    confirmSave,
    /** 取消保存二次确认 */
    cancelSave,
  };
}

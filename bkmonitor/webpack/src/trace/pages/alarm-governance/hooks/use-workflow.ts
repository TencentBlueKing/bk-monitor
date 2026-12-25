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
import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue';

import { InfoBox, Message } from 'bkui-vue';
import { cloneDeep, isEqual } from 'lodash';
import { useI18n } from 'vue-i18n';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router';

import { commitEntryDirect, mergeRows, reuseEntry } from '../services/save';
import { errorText, readGroupData, sameSnapshot } from '../services/source';
import { useGovernanceStore } from '../store/governance';
import { batchErrorField, changedRules, validateChange } from '../utils/rules';

import type {
  BatchKey,
  ChangeSet,
  DraftErrors,
  ResultRequest,
  RowsRequest,
  Rule,
  RuleErrors,
  RuleGroup,
  SaveEntry,
  UnsettledSave,
} from '../typings';

/**
 * 弹出危险操作确认框
 * @description 确认按钮为危险样式，且禁用关闭图标、快捷关闭与 ESC 关闭；用户确认或取消后以布尔值兑现结果
 * @param {string} title - 确认框标题
 * @param {string} subTitle - 确认框补充说明
 * @param {string} confirmText - 确认按钮文案
 * @param {string} [cancelText] - 取消按钮文案
 * @returns {Promise<boolean>} 用户是否确认
 */
export function confirmAction(title: string, subTitle: string, confirmText: string, cancelText?: string) {
  return new Promise<boolean>(resolve => {
    InfoBox({
      title,
      subTitle,
      confirmText,
      cancelText,
      confirmButtonTheme: 'danger',
      closeIcon: false,
      quickClose: false,
      escClose: false,
      onConfirm: () => resolve(true),
      onCancel: () => resolve(false),
    });
  });
}

/**
 * 串联列表页与配置页共用的编辑、保存与离开保护流程
 * @description 维护编辑器、批量编辑与结果抽屉状态，并统一处理路由守卫、空间切换与关闭页面前的确认；
 * 单组写入与失败恢复由 services/save 负责
 * @returns 工作流状态引用与各类操作方法
 */
export function useWorkflow() {
  const { t } = useI18n();
  const store = useGovernanceStore();
  const route = useRoute();
  const router = useRouter();
  // 两种入口共用编辑器。配置页提供 apply，只更新组内草稿。列表页省略 apply，直接写入整组。
  /** 当前打开的单行编辑器状态 */
  const editor = shallowRef<{ apply?: (row: Rule) => void; row: Rule; showErrors?: boolean }>();
  /** 当前打开的批量编辑状态 */
  const batch = shallowRef<{ apply?: (rows: Rule[]) => void; field: BatchKey; rows: Rule[] }>();
  /** 结果抽屉的请求参数 */
  const results = shallowRef<ResultRequest>();
  /** 是否存在进行中的写入任务 */
  const busy = shallowRef(false);
  /** 全局错误信息 */
  const error = shallowRef('');
  /** 反馈到编辑中的字段级错误 */
  const fieldErrors = shallowRef<DraftErrors>();
  /** 配置页本地草稿是否已修改 */
  const groupDirty = shallowRef(false);
  /** 列表结构修订号，用于触发依赖刷新 */
  const revision = shallowRef(0);
  /** 是否存在任何未保存的改动或待确认任务 */
  const dirty = computed(() => groupDirty.value || !!editor.value || !!batch.value);
  /** 复用中的离开确认结果，避免重复弹窗 */
  let leavePrompt: Promise<boolean>;
  /** 建组成功后的回调，用于把本地草稿绑定到新组 */
  let allocated: (group: RuleGroup) => void;
  /** 当前工作流是否仍然挂载 */
  let active = true;
  /** 上次写入结果未知的条目与对应的行级请求，重试时复用条目以先回读核验，避免重复写入 */
  let unsettled: undefined | UnsettledSave;

  /**
   * 跳转到指定路由
   * @param {string} name - 目标路由名称
   * @param {number} [id] - 可选的路由标识参数
   * @returns 路由跳转的 Promise
   */
  function navigate(name: string, id?: number) {
    if (name === 'alarm-governance') {
      // 新建页没有组 ID，返回列表时沿用进入前选中的规则组。
      const groupId = id ?? store.filter.group;
      return router.push({ name, query: groupId > 0 ? { groupId: String(groupId) } : {} });
    }
    return router.push({ name, params: id ? { id } : {} });
  }

  /**
   * 关闭编辑与批量编辑面板
   * @description 关闭面板并清空全局错误；面板均无本地回填回调时同时清空字段级错误
   */
  function closePanels() {
    if (!editor.value?.apply && !batch.value?.apply) fieldErrors.value = undefined;
    editor.value = undefined;
    batch.value = undefined;
    error.value = '';
  }

  /**
   * 重置工作流状态
   * @description 关闭面板并清空结果抽屉、脏标记与建组回调，递增修订号使列表重新挂载
   */
  function reset() {
    closePanels();
    fieldErrors.value = undefined;
    results.value = undefined;
    groupDirty.value = false;
    busy.value = false;
    allocated = undefined;
    unsettled = undefined;
    revision.value++;
  }

  /**
   * 离开页面前的拦截判定
   * @description 有任务进行中直接拒绝；存在未保存改动时复用同一次确认结果，避免主站与子应用守卫重复弹窗
   * @returns {Promise<boolean>} 是否允许离开
   */
  async function beforeLeave() {
    if (busy.value) return false;
    if (!dirty.value) return true;
    // 主站切空间和子应用路由守卫可能同时触发，同一次离开只让用户决定一次。
    if (!leavePrompt) {
      leavePrompt = confirmAction(t('确认离开当前页？'), t('未保存的规则修改将丢失'), t('直接离开'), t('取消')).finally(
        () => {
          leavePrompt = undefined;
        }
      );
    }
    return leavePrompt;
  }
  /**
   * 关闭或刷新浏览器前的保护
   * @description 存在未保存改动或进行中任务时触发浏览器的离开提示
   * @param {BeforeUnloadEvent} event - 页面卸载事件
   */
  function beforeUnload(event: BeforeUnloadEvent) {
    if (dirty.value || busy.value) {
      event.preventDefault();
      event.returnValue = '';
    }
  }
  onMounted(() => {
    window.__BK_WEWEB_DATA__?.registerBeforeLeave?.(async switchingSpace => {
      if (!(await beforeLeave())) return false;
      if (switchingSpace) {
        reset();
        store.stop();
      }
      return true;
    });
    window.addEventListener('beforeunload', beforeUnload);
  });
  onBeforeRouteUpdate((to, from) => to.path === from.path || beforeLeave());
  onBeforeRouteLeave(() => beforeLeave());
  onBeforeUnmount(() => {
    active = false;
    window.__BK_WEWEB_DATA__?.registerBeforeLeave?.();
    window.removeEventListener('beforeunload', beforeUnload);
  });

  /**
   * 完成整批写入后的收尾
   * @description 重置工作流、提示成功并刷新列表；配置页入口在仍挂载时返回列表页并定位到保存的规则组
   * @param {number} [createdId] - 本次新建成功的规则组 ID
   */
  async function complete(createdId?: number) {
    const wasConfig = route.name !== 'alarm-governance';
    const targetId = createdId ?? (route.name === 'alarm-governance-edit' ? Number(route.params?.id) : undefined);
    reset();
    Message({ theme: 'success', message: t('保存成功') });
    await store.refresh();
    if (active && wasConfig) await navigate('alarm-governance', targetId);
  }

  /**
   * 直接发起整组保存
   * @description 校验通过后直接写入并回读核验，成功后收尾；失败或结果未知时按接口返回信息弹出错误提示，并停留在当前页面（保持编辑面板打开）
   * @param {ChangeSet[]} changes - 待写入的变更集列表
   * @param {(group: RuleGroup) => void} [onCreated] - 建组成功后的回调，用于回填本地草稿
   * @returns {Promise<SaveEntry | undefined>} 本次写入条目，未发起写入时为 undefined
   */
  async function requestSaveDirect(changes: ChangeSet[], onCreated?: (group: RuleGroup) => void) {
    if (busy.value || !changes.length || !store.access.manage) return;
    for (const change of changes) {
      const issue = validateChange(change, store.bizId, store.data.groups, t);
      if (issue) {
        error.value = `${change.draft.group.name} · ${issue}`;
        return;
      }
    }
    error.value = '';
    fieldErrors.value = undefined;
    allocated = onCreated;
    // 上次结果未知的组复用原条目，由 checkBase 先回读核验是否已写入，避免重复追加或重复建组。
    const retained = unsettled?.entries ?? [];
    const pending = changes.map(change => reuseEntry(retained, change));
    const ctx = store.saveContext();
    busy.value = true;
    try {
      for (const entry of pending) {
        if (!active || !ctx.active()) return entry;
        await commitEntryDirect(ctx, entry);
        if (!active || !ctx.active()) return entry;
        if (entry.createdGroup) allocated?.(entry.createdGroup);
      }
      const failed = pending.find(entry => entry.state === 'failed' || entry.state === 'uncertain');
      if (failed) {
        await settleFailure(pending, failed);
        return failed;
      }
      await complete(pending.find(entry => entry.createdGroup)?.createdGroup.id);
      return pending[pending.length - 1];
    } catch (e) {
      if (active && ctx.active()) {
        const message = errorText(e, t('保存失败，请重试'));
        error.value = message;
        Message({ theme: 'error', message });
      }
    } finally {
      if (active && ctx.source === store.source) busy.value = false;
    }
  }

  /**
   * 处理整组写入失败或结果未知后的收尾
   * @description 提示失败原因；保留结果未知的条目供同一请求重试时先回读核验；
   * 跨组批改中已成功的组不能再次提交，退出本次选择并刷新列表，保留批改窗口继续修正其余组；
   * 结果未知时同样刷新列表，使其反映服务端实际状态
   * @param {SaveEntry[]} pending - 本次全部保存条目
   * @param {SaveEntry} failed - 首个失败或结果未知的条目
   */
  async function settleFailure(pending: SaveEntry[], failed: SaveEntry) {
    if (failed.fieldErrors) fieldErrors.value = failed.fieldErrors;
    const message = revisionMessage(failed) || failed.error || t('保存失败，请重试');
    error.value = message;
    Message({ theme: 'error', message });
    const confirmed = new Set(pending.filter(entry => entry.state === 'confirmed').map(entry => entry.saved.group.id));
    const uncertain = pending.filter(entry => entry.state === 'uncertain');
    unsettled = uncertain.length
      ? {
          entries: uncertain,
          changes: pending.filter(entry => entry.state !== 'confirmed').map(entry => entry.change),
        }
      : undefined;
    if (!confirmed.size && !uncertain.length) return;
    if (batch.value && confirmed.size)
      batch.value = { ...batch.value, rows: batch.value.rows.filter(row => !confirmed.has(row.groupId)) };
    revision.value++;
    await store.refresh();
  }

  /**
   * 确认列表气泡中的单行启停或删除
   * @description 仅在空闲、草稿无改动、列表未刷新且规则组可编辑时执行；气泡确认后按整组直接写入并回读核验，
   * 失败时按接口返回信息提示
   * @param {'remove' | 'toggle'} action - 行操作类型
   * @param {Rule} row - 操作目标行
   */
  async function confirmRow(action: 'remove' | 'toggle', row: Rule) {
    if (busy.value || dirty.value || store.refreshing || !row.id || !store.editable(store.groupMap.get(row.groupId)))
      return;
    await (action === 'remove'
      ? requestRows([row], [], [row.id])
      : requestRows([row], [{ ...row, enabled: !row.enabled }]));
  }

  /**
   * 发起行级批量变更
   * @description 先按组重读并合并出变更集，再交由整组直接保存流程处理；转交前释放合并期间的忙状态
   * @param {Rule[]} originals - 原始行快照
   * @param {Rule[]} updates - 编辑后的行
   * @param {number[]} [deleted] - 需要删除的已保存行标识
   */
  async function requestRows(originals: Rule[], updates: Rule[], deleted: number[] = []) {
    if (busy.value || !store.access.manage) return;
    busy.value = true;
    error.value = '';
    const ctx = store.saveContext();
    try {
      const request = { originals, updates, deleted };
      // 同一请求重试，或跨组批改移除已确认组后只重提剩余未确认组时，沿用原变更集；
      // 重读基线会把已生效的写入当作新增或冲突。
      const retained = unsettled?.changes ?? [];
      const retainedGroups = new Set(retained.map(change => change.base.group.id));
      const touched = new Set([...originals, ...updates].map(row => row.groupId));
      const changes =
        unsettled?.request && isEqual(unsettled.request, request)
          ? unsettled.changes
          : isSubsetRetry(request, unsettled?.request, retainedGroups)
            ? retained.filter(change => touched.has(change.base.group.id))
            : await mergeRows(ctx, originals, updates, deleted);
      if (!active || !ctx.active()) return;
      busy.value = false;
      const previous = unsettled;
      await requestSaveDirect(changes);
      // 本次产生了新的未知结果，记录其行级请求，同一请求重试时才沿用原变更集。
      if (unsettled && unsettled !== previous) unsettled.request = cloneDeep(request);
    } catch (e) {
      if (active && ctx.source === store.source) {
        busy.value = false;
        error.value = errorText(e, t('规则加载失败'));
      }
    }
  }

  /** 单行或批改也提交整组。后台指出的其他行或隐藏字段只能在顶部保留原行号和原因。 */
  function revisionMessage(entry: SaveEntry) {
    const feedback = entry.fieldErrors;
    if (!feedback) return entry.error;
    if (!editor.value && !batch.value) return feedback.form;
    if (Object.keys(feedback.group).length) return entry.error;
    const field = batch.value?.field;
    const targets = field ? new Set(changedRules(entry.change).map(row => row.key)) : undefined;
    for (const [key, issues] of feedback.rows) {
      if (editor.value && editor.value.row.key !== key) return entry.error;
      if (
        field &&
        (!targets?.has(key) || Object.keys(issues).some(name => !batchErrorField(field, name as keyof RuleErrors)))
      ) {
        return entry.error;
      }
    }
    return feedback.form;
  }

  /**
   * 打开单行编辑器
   * @param {Rule} row - 待编辑的规则行
   * @param {(row: Rule) => void} [apply] - 配置页本地回填回调，省略时进入整组流程
   * @param {boolean} [showErrors] - 是否立即展示字段级错误
   */
  function openEditor(row: Rule, apply?: (row: Rule) => void, showErrors = false) {
    error.value = '';
    editor.value = { row, apply, showErrors };
  }

  /**
   * 打开批量编辑面板
   * @param {BatchKey} field - 批量修改的字段
   * @param {Rule[]} rows - 参与批量修改的规则行
   * @param {(rows: Rule[]) => void} [apply] - 配置页本地回填回调
   */
  function openBatch(field: BatchKey, rows: Rule[], apply?: (rows: Rule[]) => void) {
    error.value = '';
    batch.value = { rows, field, apply };
  }

  /**
   * 保存单行编辑器结果
   * @description 有本地回填回调时直接合入草稿，否则进入行级变更流程
   * @param {Rule} row - 编辑后的规则行
   */
  function saveEditor(row: Rule) {
    if (editor.value.apply) {
      editor.value.apply(row);
      closePanels();
    } else void requestRows(row.id ? [editor.value.row] : [], [row]);
  }

  /**
   * 保存批量编辑结果
   * @description 有本地回填回调时直接合入草稿，否则进入行级变更流程
   * @param {Rule[]} originals - 原始行快照
   * @param {Rule[]} rows - 编辑后的规则行
   */
  function saveBatch(originals: Rule[], rows: Rule[]) {
    if (batch.value.apply) {
      batch.value.apply(rows);
      closePanels();
    } else void requestRows(originals, rows);
  }

  /**
   * 删除规则组
   * @description 回读组数据并确认后，再次核对快照未变化才执行删除，成功后递增修订号并刷新列表
   * @param {RuleGroup} group - 待删除的规则组
   */
  async function removeGroup(group: RuleGroup) {
    if (busy.value || !store.editable(group)) return;
    const ctx = store.saveContext();
    busy.value = true;
    error.value = '';
    try {
      const original = await readGroupData(ctx.source, group.id, t);
      if (!ctx.active()) return;
      if (!store.editable(original.group)) throw new Error(t('当前规则组不可编辑或不支持 R2'));
      const ok = await confirmAction(
        t('删除规则组？'),
        t('将删除「{name}」及其中的 {count} 条规则，删除后无法恢复。', {
          name: original.group.name,
          count: original.rules.length,
        }),
        t('删除'),
        t('取消')
      );
      if (!ok || !ctx.active()) return;
      // 确认框里展示的是第一次读取的规则数量，等待确认期间若有变化则中止删除。
      const current = await readGroupData(ctx.source, group.id, t);
      if (!sameSnapshot(original, current)) throw new Error(t('规则已被其他人修改，请重新加载后核对'));
      if (!ctx.active()) return;
      await ctx.source.destroy(group.id);
      if (!ctx.active()) return;
      revision.value++;
      await store.refresh();
    } catch (e) {
      if (ctx.active()) error.value = errorText(e, t('删除失败，请刷新后核对'));
    } finally {
      if (active && ctx.source === store.source) busy.value = false;
    }
  }

  return {
    /** 当前打开的单行编辑器状态 */
    editor,
    /** 当前打开的批量编辑状态 */
    batch,
    /** 结果抽屉的请求参数 */
    results,
    /** 是否存在进行中的写入任务 */
    busy,
    /** 全局错误信息 */
    error,
    /** 反馈到编辑中的字段级错误 */
    fieldErrors,
    /** 配置页本地草稿是否已修改 */
    groupDirty,
    /** 列表结构修订号 */
    revision,
    /** 是否存在任何未保存的改动或待确认任务 */
    dirty,
    /** 打开单行编辑器 */
    openEditor,
    /** 打开批量编辑面板 */
    openBatch,
    /** 保存单行编辑器结果 */
    saveEditor,
    /** 保存批量编辑结果 */
    saveBatch,
    /** 关闭编辑与批量编辑面板 */
    closePanels,
    /** 重置工作流状态 */
    reset,
    /** 跳转到指定路由 */
    navigate,
    /** 确认列表气泡中的单行启停或删除 */
    confirmRow,
    /** 发起行级批量变更 */
    requestRows,
    /** 直接发起整组保存 */
    requestSaveDirect,
    /** 删除规则组 */
    removeGroup,
  };
}

/**
 * 判断行级请求是否为上次未确认请求去掉已确认组后的组级子集
 * @description 当前请求涉及的规则组必须都在保留的变更集内，且每个涉及组的原始行与编辑行集合、内容都与上次请求完全一致；
 * 仅允许去掉整个已确认组，不允许只重选组内部分行，用于跨组批改部分成功后只重提剩余组
 * @param {RowsRequest} request - 本次行级请求
 * @param {RowsRequest | undefined} stored - 上次结果未知时保存的行级请求
 * @param {Set<number>} groups - 上次未确认变更集涉及的规则组标识
 * @returns {boolean} 是否可按保留的未确认部分复用原变更集与条目
 */
function isSubsetRetry(request: RowsRequest, stored: RowsRequest | undefined, groups: Set<number>) {
  if (!stored || !isEqual(request.deleted, stored.deleted)) return false;
  const rows = [...request.originals, ...request.updates];
  if (!rows.length || rows.some(row => !groups.has(row.groupId))) return false;
  const retryGroups = new Set(rows.map(row => row.groupId));
  const sameRows = (current: Rule[], previous: Rule[]) => {
    const expected = previous.filter(row => retryGroups.has(row.groupId));
    if (current.length !== expected.length) return false;
    const byKey = new Map(expected.map(row => [row.key, row]));
    return (
      byKey.size === expected.length &&
      new Set(current.map(row => row.key)).size === current.length &&
      current.every(row => isEqual(row, byKey.get(row.key)))
    );
  };
  return sameRows(request.originals, stored.originals) && sameRows(request.updates, stored.updates);
}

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
import { useI18n } from 'vue-i18n';
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router';

import { type SaveEntry, commitEntry, createEntry, mergeRows, previewEntry } from '../services/save';
import { errorText, readGroupData, sameSnapshot } from '../services/source';
import { useGovernanceStore } from '../store/governance';
import { type DraftErrors, validateChange } from '../utils/rules';
import { handleTransformToTimestamp } from '@/components/time-range/utils';

import type { BatchKey, ChangeSet, GroupData, MatchGroup, Rule, RuleGroup, TimeWindow } from '../typings';

/** 全局调试可携带编辑中的草稿。展开保存摘要时，initial 和 range 共同还原用户确认前看到的那次预览。 */
export interface ResultRequest {
  draft?: GroupData;
  focus?: number;
  history?: boolean;
  initial?: MatchGroup[];
  range?: TimeWindow;
}

export type Workflow = ReturnType<typeof useWorkflow>;

export function confirmAction(title: string, subTitle: string, confirmText: string) {
  return new Promise<boolean>(resolve => {
    InfoBox({
      title,
      subTitle,
      confirmText,
      confirmButtonTheme: 'danger',
      closeIcon: false,
      quickClose: false,
      escClose: false,
      onConfirm: () => resolve(true),
      onCancel: () => resolve(false),
    });
  });
}

/** 串联列表与配置页共用的编辑、预览、确认和离开保护。单组写入与失败恢复由 services/save 负责。 */
export function useWorkflow() {
  const { t } = useI18n();
  const store = useGovernanceStore();
  const route = useRoute();
  const router = useRouter();
  // 两种入口共用编辑器。配置页提供 apply，只更新组内草稿。列表页省略 apply，进入整组预览流程。
  const editor = shallowRef<{ apply?: (row: Rule) => void; row: Rule; showErrors?: boolean }>();
  const batch = shallowRef<{ apply?: (rows: Rule[]) => void; field: BatchKey; rows: Rule[] }>();
  const results = shallowRef<ResultRequest>();
  const entries = shallowRef<SaveEntry[]>([]);
  const busy = shallowRef(false);
  const error = shallowRef('');
  const fieldErrors = shallowRef<DraftErrors>();
  const groupDirty = shallowRef(false);
  const revision = shallowRef(0);
  const dirty = computed(() => groupDirty.value || !!editor.value || !!batch.value || !!entries.value.length);
  let range: TimeWindow;
  let leavePrompt: Promise<boolean>;
  let allocated: (group: RuleGroup) => void;
  let active = true;

  function navigate(name: string, id?: number) {
    const query =
      process.env.NODE_ENV === 'development' && route.query.governanceMock
        ? { governanceMock: route.query.governanceMock }
        : {};
    return router.push({ name, params: id ? { id } : {}, query });
  }

  function closePanels() {
    if (!editor.value?.apply && !batch.value?.apply) fieldErrors.value = undefined;
    editor.value = undefined;
    batch.value = undefined;
    error.value = '';
  }

  function reset() {
    closePanels();
    fieldErrors.value = undefined;
    entries.value = [];
    results.value = undefined;
    groupDirty.value = false;
    busy.value = false;
    allocated = undefined;
    revision.value++;
  }

  async function beforeLeave() {
    if (busy.value) return false;
    if (!dirty.value) return true;
    // 主站切空间和子应用路由守卫可能同时触发，同一次离开只让用户决定一次。
    if (!leavePrompt) {
      leavePrompt = confirmAction(t('确认离开当前页？'), t('未保存的规则修改将丢失'), t('直接离开')).finally(() => {
        leavePrompt = undefined;
      });
    }
    return leavePrompt;
  }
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
  onBeforeRouteUpdate((to, from) => to.fullPath === from.fullPath || beforeLeave());
  onBeforeRouteLeave(() => beforeLeave());
  onBeforeUnmount(() => {
    active = false;
    window.__BK_WEWEB_DATA__?.registerBeforeLeave?.();
    window.removeEventListener('beforeunload', beforeUnload);
  });

  async function complete() {
    const wasConfig = route.name !== 'alarm-governance';
    reset();
    Message({ theme: 'success', message: t('保存成功') });
    await store.refresh();
    if (active && wasConfig) await navigate('alarm-governance');
  }

  /** 每次 A5 只替换一个组。各组共享一个采样窗口，但结果不能相加作为联合模拟。 */
  async function run(phase: 'commit' | 'preview') {
    if (busy.value || !entries.value.length) return;
    const ctx = store.saveContext();
    const pending = entries.value;
    busy.value = true;
    if (phase === 'preview') range = handleTransformToTimestamp(['now-7d', 'now']);
    try {
      for (const entry of pending) {
        if (!active || !ctx.active()) return;
        if (entry.state === 'confirmed') continue;
        const task = phase === 'preview' ? previewEntry(ctx, entry, range) : commitEntry(ctx, entry);
        // 服务在原对象上更新状态。shallowRef 需要在请求发起和结束时分别替换数组，摘要才能逐组显示进度。
        entries.value = [...pending];
        await task;
        if (!active || !ctx.active()) return;
        if (entry.createdGroup) allocated?.(entry.createdGroup);
        entries.value = [...pending];
      }
      if (pending.every(entry => entry.state === 'confirmed')) await complete();
    } finally {
      if (active && ctx.source === store.source) busy.value = false;
    }
  }

  function requestSave(changes: ChangeSet[], onCreated?: (group: RuleGroup) => void) {
    if (busy.value || !changes.length || !store.access.manage) return;
    fieldErrors.value = undefined;
    for (const change of changes) {
      const issue = validateChange(change, store.bizId, store.data.groups, t);
      if (issue) {
        error.value = `${change.draft.group.name} · ${issue}`;
        return;
      }
    }
    error.value = '';
    allocated = onCreated;
    entries.value = changes.map(createEntry);
    void run('preview');
  }

  // 列表气泡只确认当前行的启停或删除。保留整组调试和回读，失败时再交给摘要核验、重试。
  async function confirmRow(action: 'remove' | 'toggle', row: Rule) {
    if (busy.value || dirty.value || store.refreshing || !row.id || !store.editable(store.groupMap.get(row.groupId))) return;
    const ctx = store.saveContext();
    busy.value = true;
    error.value = '';
    try {
      const [change] = action === 'remove'
        ? await mergeRows(ctx, [row], [], [row.id])
        : await mergeRows(ctx, [row], [{ ...row, enabled: !row.enabled }]);
      if (!active || !ctx.active()) return;
      const entry = createEntry(change);
      range = handleTransformToTimestamp(['now-7d', 'now']);
      await previewEntry(ctx, entry, range);
      if (!active || !ctx.active()) return;
      if (entry.state === 'ready') await commitEntry(ctx, entry);
      if (!active || !ctx.active()) return;
      if (entry.state === 'confirmed') await complete();
      else entries.value = [entry];
    } catch (e) {
      if (active && ctx.active()) error.value = errorText(e, t('规则加载失败'));
    } finally {
      if (active && ctx.source === store.source) busy.value = false;
    }
  }

  async function requestRows(originals: Rule[], updates: Rule[], deleted: number[] = []) {
    if (busy.value || !store.access.manage) return;
    busy.value = true;
    error.value = '';
    const ctx = store.saveContext();
    try {
      const changes = await mergeRows(ctx, originals, updates, deleted);
      if (!active || !ctx.active()) return;
      busy.value = false;
      requestSave(changes);
    } catch (e) {
      if (active && ctx.source === store.source) {
        busy.value = false;
        error.value = errorText(e, t('规则加载失败'));
      }
    }
  }

  async function dismissSummary() {
    if (busy.value) return;
    // 只要有一组可能已写入，关闭摘要就要重新拉取列表，不能把关闭当成整批撤销。
    const partial = entries.value.some(
      entry => entry.state === 'confirmed' || entry.state === 'uncertain' || entry.createdId
    );
    if (
      partial &&
      !(await confirmAction(t('退出保存确认？'), t('已写入的配置不会撤销。请核对最新结果后再编辑。'), t('退出并刷新')))
    )
      return;
    // 只把未发生写入的字段反馈带回仍在编辑的草稿。部分写入继续走原有核验/刷新流程。
    if (!partial && (editor.value || batch.value || route.name !== 'alarm-governance')) {
      const errors = entries.value.map(entry => entry.fieldErrors).filter(Boolean);
      if (errors.length) {
        fieldErrors.value = { group: errors[0].group, rows: new Map(errors.flatMap(item => [...item.rows])) };
      }
    }
    entries.value = [];
    if (partial) {
      closePanels();
      revision.value++;
      await store.refresh();
    }
  }

  function openEditor(row: Rule, apply?: (row: Rule) => void, showErrors = false) {
    error.value = '';
    editor.value = { row, apply, showErrors };
  }

  function openBatch(field: BatchKey, rows: Rule[], apply?: (rows: Rule[]) => void) {
    error.value = '';
    batch.value = { rows, field, apply };
  }

  function saveEditor(row: Rule) {
    if (editor.value.apply) {
      editor.value.apply(row);
      closePanels();
    } else void requestRows(row.id ? [editor.value.row] : [], [row]);
  }

  function saveBatch(originals: Rule[], rows: Rule[]) {
    if (batch.value.apply) {
      batch.value.apply(rows);
      closePanels();
    } else void requestRows(originals, rows);
  }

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
        t('删除')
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

  function showPreview(entry: SaveEntry) {
    const { draft } = entry.change;
    results.value = {
      draft: entry.createdId ? { ...draft, group: { ...draft.group, id: entry.createdId } } : draft,
      initial: entry.preview,
      range,
      focus: draft.group.id ?? entry.createdId ?? null,
    };
  }

  return {
    editor,
    batch,
    results,
    entries,
    busy,
    error,
    fieldErrors,
    groupDirty,
    revision,
    dirty,
    openEditor,
    openBatch,
    saveEditor,
    saveBatch,
    closePanels,
    reset,
    navigate,
    confirmRow,
    requestRows,
    requestSave,
    run,
    dismissSummary,
    showPreview,
    removeGroup,
  };
}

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
import { type Ref, computed, onScopeDispose, shallowRef, watch } from 'vue';

import { Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { saveCollectionTask } from '../services/collection';
import { getCollectionExecution } from '../services/collection-history';
import { getCollectionResults } from '../services/collection-results';
import { collectionTypeLabels } from '../utils/collection';
import { resultStatusLabels } from '../utils/collection-history';
import {
  buildHostCollectionPayload,
  executionResultRows,
  resultExecutionKey,
  resultRowKey,
} from '../utils/collection-results';
import { useCollectionTableColumns } from './use-collection-table-columns';
import { usePagedList } from './use-paged-list';

import type { SelectionRange } from '../types';
import type {
  CollectionExecutionColumn,
  CollectionExecutionDetail,
  CollectionResultSelection,
} from '../types/collection-history';
import type { CollectionHostResult, CollectionResultsState } from '../types/collection-results';

const PAGE_LIMIT = 20;

// 表格追加的操作列 key
export const collectionResultOperationField = 'row-operation';

// 结果列表默认展示列，其余列可在列设置中开启；用户调整后走本地缓存
const defaultResultFields = [
  'ip',
  'processes',
  'collection_type',
  'started_at',
  'task',
  'status',
  collectionResultOperationField,
];

// 结果列表显示列与列宽的本地缓存 key；执行范围的列由后端下发，与默认列表分开存储
const resultColumnsStorageKey = 'trace_profiling_collection_result_columns';
const executionResultColumnsStorageKey = 'trace_profiling_collection_execution_result_columns';

// 需要轮询刷新的过渡态：采集中、解析中；到终态后停止
const pendingResultStatuses = ['running', 'parsing'];

export function useCollectionResults({
  bizId,
  state,
  selection,
  range,
  revision,
  readonly,
  onCreated,
  resolveRange,
}: {
  bizId: Ref<number>;
  onCreated: () => void;
  range: Ref<null | SelectionRange>;
  readonly: Ref<boolean>;
  // 重新解析时间表达式；相对时间在每次查询时取最新边界
  resolveRange?: () => SelectionRange | undefined;
  revision: Ref<number>;
  // 当前选中的结果行，执行范围回填与选中态都以此为准
  selection: Ref<CollectionResultSelection | null>;
  state: Ref<CollectionResultsState>;
}) {
  const { t } = useI18n();
  // 执行范围下后端下发的列定义；缺省时结果页沿用固定列
  const hostColumnDefinitions = shallowRef<CollectionExecutionColumn[] | null>(null);
  // 执行范围下的执行详情，结果页用其中的任务名与主机 IP 回填筛选条件
  const executionDetail = shallowRef<CollectionExecutionDetail | null>(null);
  const pending = shallowRef<CollectionHostResult | null>(null);
  const busy = shallowRef(false);
  const actionError = shallowRef('');
  let actionController: AbortController | undefined;

  const list = usePagedList<CollectionHostResult>({
    pageSize: PAGE_LIMIT,
    rowKey: resultRowKey,
    range: () => range.value,
    resolveRange,
    // 执行范围的行由执行详情透传，不分页
    singlePage: () => !!state.value.execution,
    watchSources: [bizId, () => state.value.filters, () => state.value.execution, range, revision],
    errorMessage: '采集结果加载失败，请重试',
    hasPending: rows => rows.some(row => pendingResultStatuses.includes(row.status)),
    // 提交重新采集期间不触发静默轮询
    pollBlocked: () => busy.value,
    onReset: () => {
      hostColumnDefinitions.value = null;
      executionDetail.value = null;
    },
    requestPage: async ({ range: queryRange, offset, signal }) => {
      console.log('requestPage');
      const execution = state.value.execution;
      const detail = execution ? await getCollectionExecution(bizId.value, execution, signal) : null;
      if (signal.aborted) return { data: [] };
      executionDetail.value = detail;
      hostColumnDefinitions.value = detail?.host_columns?.length ? detail.host_columns : null;
      if (detail) return { data: executionResultRows(detail), hasMore: false };
      const result = await getCollectionResults(
        bizId.value,
        queryRange as SelectionRange,
        state.value.filters,
        offset,
        signal
      );
      return { data: result.data, total: result.total };
    },
  });
  // 执行范围的条件在筛选器中回填展示：列表仍按执行详情查询，条件只在展示层叠加，
  // 用户改动任一条件即由 patch 退出执行范围并按新条件查询
  const displayFilters = computed(() => {
    const execution = state.value.execution;
    if (!execution) return state.value.filters;
    const detail = executionDetail.value;
    const ip =
      selection.value?.scope === 'host'
        ? detail?.hosts.find(host => host.bk_host_id === selection.value?.bk_host_id)?.ip
        : '';
    return {
      ...state.value.filters,
      task_id: execution.task_id ?? null,
      task_name: execution.task_id ? '' : detail?.task_name || '',
      ips: ip ? [ip] : state.value.filters.ips,
    };
  });
  // 按任务 ID 筛选时用于任务下拉回显的任务名：执行详情返回后记住，退出执行范围仍按 ID 筛选就继续回显，清除任务 ID 后丢弃
  const historyTaskName = shallowRef('');
  watch(
    () => [displayFilters.value.task_id, executionDetail.value?.task_name || ''] as const,
    ([taskId, name], previous) => {
      if (!taskId) {
        historyTaskName.value = '';
        return;
      }
      // 详情请求会先清空 executionDetail；任务 ID 已变时不能继续显示上一个任务名
      if (previous && previous[0] !== taskId && !name) {
        historyTaskName.value = '';
        return;
      }
      if (name) historyTaskName.value = name;
    }
  );
  // 已生效筛选的摘要：采集类型与状态来自表格列筛选，其余条件来自面板
  const filterSummary = computed(() => {
    const conditions: string[] = [];
    const append = (label: string, values: string[]) => {
      if (values.length) conditions.push(t('{label}：{value}', { label, value: values.join(',') }));
    };
    const value = state.value.filters;
    // 按任务 ID 筛选时优先展示执行详情回填的任务名，取不到才退化为 ID
    const name = value.task_id ? historyTaskName.value || String(value.task_id) : value.task_name;
    append('IP', value.ips);
    append(t('任务'), name ? [name] : []);
    // 进程名与 PID 共用面板里的「进程」入口，摘要也合并到一项
    append(t('进程'), [...value.process_names, ...value.process_pids]);
    append(
      t('采集类型'),
      value.collection_type.map(type => collectionTypeLabels[type] || type)
    );
    append(
      t('状态'),
      value.status.map(status => t((resultStatusLabels as Record<string, string>)[status] || status))
    );
    return conditions.join('; ');
  });
  // 有筛选且已拿到结果总数时展示摘要行；无结果交给空态，避免占住表格首行
  const showFilterSummary = computed(
    () => !!filterSummary.value && list.total.value !== null && !!list.rows.value.length
  );
  const filtered = computed(() => {
    const value = state.value.filters;
    return !!(
      value.ips.length ||
      value.task_name ||
      value.process_names.length ||
      value.process_pids.length ||
      value.collection_type.length ||
      value.status.length
    );
  });
  // 表格行附加稳定行 key，翻页追加时避免行组件错位
  const tableRows = computed(() => list.rows.value.map(row => ({ ...row, resultKey: resultRowKey(row) })));
  const selectedRow = computed(() =>
    list.rows.value.find(
      row =>
        selection.value?.scope === 'host' &&
        row.bk_host_id === selection.value.bk_host_id &&
        row.scheduled_at === selection.value.scheduled_at &&
        row.task.schedule_type === selection.value.schedule_type &&
        row.task.task_id === selection.value.task_id
    )
  );

  function reload() {
    if (list.rows.value.length) return list.loadMore();
    return list.refresh();
  }

  // 执行范围下优先使用后端下发的列定义，缺省时沿用固定列
  const hostColumns = computed(() => (state.value.execution ? hostColumnDefinitions.value : null));
  // 当前模式的可用列 key：业务列 + 表格追加的操作列
  const columnKeys = computed(() =>
    hostColumns.value?.length
      ? [...hostColumns.value.map(column => column.field), collectionResultOperationField]
      : defaultResultFields
  );
  // 锁定列：目标 IP 是查看结果的入口，操作列承载行操作，列设置中置灰且始终显示
  const lockedColumns = computed(() =>
    ['ip', collectionResultOperationField].filter(field => columnKeys.value.includes(field))
  );
  // 显示列与列宽按列表模式分别缓存，执行范围未返回后端列前不写默认列
  const { displayColumns, fieldsWidthConfig, changeColumns, changeColumnWidths } = useCollectionTableColumns({
    storageKey: () => (state.value.execution ? executionResultColumnsStorageKey : resultColumnsStorageKey),
    defaultColumns: () => (state.value.execution ? [] : defaultResultFields),
    validColumnKeys: () => columnKeys.value,
    lockedColumns: () => lockedColumns.value,
    fallbackToAllColumns: true,
  });

  function requestRerun(row: CollectionHostResult) {
    if (readonly.value || busy.value || row.status === 'running') return;
    pending.value = row;
    actionError.value = '';
  }

  async function confirmRerun() {
    if (readonly.value || busy.value || !pending.value) return;
    const row = pending.value;
    const current = new AbortController();
    actionController = current;
    busy.value = true;
    actionError.value = '';
    try {
      const detail = await getCollectionExecution(bizId.value, resultExecutionKey(row), current.signal);
      if (current.signal.aborted || readonly.value) return;
      await saveCollectionTask(
        buildHostCollectionPayload(detail, row.bk_host_id, bizId.value),
        undefined,
        current.signal
      );
      if (current.signal.aborted) return;
      pending.value = null;
      Message({ theme: 'success', message: t('采集任务已创建') });
      onCreated();
    } catch (e) {
      if (!current.signal.aborted) actionError.value = t((e as Error)?.message || '重新采集失败，请重试');
    } finally {
      if (!current.signal.aborted) busy.value = false;
    }
  }

  watch(
    bizId,
    () => {
      actionController?.abort();
      busy.value = false;
      pending.value = null;
      actionError.value = '';
    },
    { flush: 'sync' }
  );
  onScopeDispose(() => actionController?.abort());

  return {
    ...list,
    hostColumns,
    executionDetail,
    pending,
    busy,
    actionError,
    displayFilters,
    historyTaskName,
    filterSummary,
    showFilterSummary,
    filtered,
    tableRows,
    selectedRow,
    displayColumns,
    lockedColumns,
    fieldsWidthConfig,
    reload,
    changeColumns,
    changeColumnWidths,
    requestRerun,
    confirmRerun,
  };
}

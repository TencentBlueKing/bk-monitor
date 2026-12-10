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
import { type Ref, computed, shallowRef } from 'vue';

import { useI18n } from 'vue-i18n';

import { COLLECTION_HISTORY_PAGE_SIZE, getCollectionHistory } from '../services/collection-history';
import { collectionMethodLabels, collectionTypeLabels, scheduleLabels } from '../utils/collection';
import { executionRowKey, executionStatusLabels } from '../utils/collection-history';
import { useCollectionTableColumns } from './use-collection-table-columns';
import { usePagedList } from './use-paged-list';

import type { SelectionRange } from '../types';
import type { CollectionExecution, CollectionHistoryFilters, CollectionTaskColumn } from '../types/collection-history';
import type { SortInfo, TableSort } from '@blueking/tdesign-ui';

export type UseCollectionHistoryReturn = ReturnType<typeof useCollectionHistory>;

// 后端列定义只保证是数组，元素结构仍需运行时校验，避免异常数据中断表格渲染
const isTaskColumn = (value: unknown): value is CollectionTaskColumn =>
  !!value && typeof value === 'object' && typeof (value as CollectionTaskColumn).field === 'string';

// 未下发 task_columns 时回退的默认列，列名在渲染时翻译
const fallbackTaskColumns: CollectionTaskColumn[] = [
  { field: 'task_name', name: 'trace-任务名称', type: 'text' },
  { field: 'collection_type', name: '采集进程', type: 'text' },
  { field: 'hosts', name: '目标', type: 'text' },
  { field: 'schedule_type', name: '执行方式', type: 'text' },
  { field: 'started_at', name: '开始时间', type: 'datetime' },
  { field: 'duration_ms', name: '耗时', type: 'duration' },
  { field: 'execution_status', name: '采集结果', type: 'status' },
];

// 任务历史默认展示列，其余列可在列设置中开启；用户调整后走本地缓存
const defaultHistoryFields = [
  'id',
  'task_name',
  'schedule_type',
  'collection_method',
  'collection_type',
  'creator',
  'scheduled_at',
  'started_at',
  'execution_status',
  'operations',
];

// 任务历史显示列与列宽的本地缓存 key
const historyColumnsStorageKey = 'trace_profiling_collection_history_columns';

// 需要轮询刷新的过渡态：采集中、解析中；到终态后停止
const pendingExecutionStatuses = ['running', 'parsing'];

export function useCollectionHistory({
  bizId,
  filters,
  range,
  revision,
  resolveRange,
  taskName,
}: {
  bizId: Ref<number>;
  filters: Ref<CollectionHistoryFilters>;
  range: Ref<SelectionRange>;
  // 重新解析时间表达式；相对时间在每次查询时取最新边界
  resolveRange?: () => SelectionRange | undefined;
  revision: Ref<number>;
  // 按任务 ID 筛选时的任务名，用于筛选摘要回显
  taskName: Ref<string>;
}) {
  const { t } = useI18n();
  // 后端下发的表头列定义；缺省时组件回退默认列
  const taskColumns = shallowRef<CollectionTaskColumn[]>([]);
  const list = usePagedList<CollectionExecution>({
    pageSize: COLLECTION_HISTORY_PAGE_SIZE,
    rowKey: executionRowKey,
    range: () => range.value,
    resolveRange,
    watchSources: [bizId, filters, range, revision],
    errorMessage: '采集历史加载失败，请重试',
    hasPending: rows => rows.some(row => pendingExecutionStatuses.includes(row.execution_status)),
    requestPage: async ({ range: queryRange, offset, signal }) => {
      const result = await getCollectionHistory(
        bizId.value,
        queryRange as SelectionRange,
        filters.value,
        offset,
        signal
      );
      // 翻页响应可能不带列定义，仅在结构有效的下发时覆盖
      if (Array.isArray(result.task_columns)) {
        const columns = result.task_columns.filter(isTaskColumn);
        if (columns.length) taskColumns.value = columns;
      }
      return { data: result.data, total: result.total };
    },
  });
  // 列定义优先取后端下发的 task_columns，缺失时回退默认列并翻译列名
  const columns = computed(() => {
    const source = taskColumns.value.length
      ? taskColumns.value
      : fallbackTaskColumns.map(column => ({ ...column, name: t(column.name) }));
    const seenFields = new Set<string>();
    return source.filter(column => {
      if (!column.field || column.field === 'operations' || seenFields.has(column.field)) return false;
      seenFields.add(column.field);
      return true;
    });
  });
  // 面板与表格列任一筛选生效时，空态区分无匹配结果与暂无数据
  const filtered = computed(() => {
    const value = filters.value;
    return !!(
      value.task_id ||
      value.task_name ||
      value.status.length ||
      value.schedule_types.length ||
      value.collection_method.length ||
      value.collection_type.length ||
      value.ips.length ||
      value.process_names.length ||
      value.process_pids.length
    );
  });
  // 已生效筛选的摘要：key 优先取表格列标题，值优先取别名
  const filterSummary = computed(() => {
    const conditions: string[] = [];
    const append = (label: string, values: string[]) => {
      if (values.length) conditions.push(t('{label}：{value}', { label, value: values.join(',') }));
    };
    const columnTitle = (field: string, fallback: string) =>
      columns.value.find(column => column.field === field)?.name || t(fallback);
    const value = filters.value;
    const name = value.task_id ? taskName.value || String(value.task_id) : value.task_name;
    append('IP', value.ips);
    append(t('任务'), name ? [name] : []);
    // 进程名与 PID 共用面板里的「进程」入口，摘要也合并到一项
    append(t('进程'), [...value.process_names, ...value.process_pids]);
    append(
      columnTitle('collection_method', '采集方式'),
      value.collection_method.map(item => collectionMethodLabels[item] || item)
    );
    append(
      columnTitle('collection_type', '采集类型'),
      value.collection_type.map(item => collectionTypeLabels[item] || item)
    );
    append(
      columnTitle('schedule_type', '执行方式'),
      value.schedule_types.map(item => t((scheduleLabels as Record<string, string>)[item] || item))
    );
    append(
      columnTitle('execution_status', '采集结果'),
      value.status.map(item => t((executionStatusLabels as Record<string, string>)[item] || item))
    );
    return conditions.join('; ');
  });
  // 有筛选且已拿到结果总数时展示摘要行；无结果交给空态，避免占住表格首行
  const showFilterSummary = computed(
    () => !!filterSummary.value && list.total.value !== null && !!list.rows.value.length
  );
  // 可配置的列 key：业务列 + 表格追加的操作列
  const columnKeys = computed(() => [...columns.value.map(column => column.field), 'operations']);
  // 锁定列：任务名称与操作列是行入口，列设置中置灰且始终显示
  const lockedColumns = computed(() =>
    ['id', 'task_name', 'operations'].filter(field => columnKeys.value.includes(field))
  );
  // 默认列取固定字段而非当前可用列，避免后端列未下发时把默认列写死在缓存里
  const { displayColumns, fieldsWidthConfig, changeColumns, changeColumnWidths } = useCollectionTableColumns({
    storageKey: historyColumnsStorageKey,
    defaultColumns: () => defaultHistoryFields,
    validColumnKeys: () => columnKeys.value,
    lockedColumns: () => lockedColumns.value,
  });
  // tdesign 的 sorter: true 只负责图标与事件，本地排序需自行按 sortInfo 排序
  const sortInfo = shallowRef<null | SortInfo>(null);
  const tableRows = computed(() => {
    const rows = list.rows.value.map(row => ({ ...row, executionKey: executionRowKey(row) }));
    const info = sortInfo.value;
    const field = info?.sortBy;
    if (field !== 'started_at' && field !== 'finished_at') return rows;
    // 执行中的结束时间为 null，空值不参与数值比较、固定排在末尾
    return rows.sort((a, b) => {
      const av = typeof a[field] === 'number' ? a[field] : null;
      const bv = typeof b[field] === 'number' ? b[field] : null;
      if (av === null || bv === null) return av === bv ? 0 : av === null ? 1 : -1;
      return info?.descending ? bv - av : av - bv;
    });
  });
  function changeSort(value: TableSort) {
    const info = Array.isArray(value) ? value[0] : value;
    sortInfo.value = info?.sortBy ? info : null;
  }
  // 已有数据时追加加载失败：重试只补拉下一页，避免清空已加载的行
  function reload() {
    if (list.rows.value.length) return list.loadMore();
    return list.refresh();
  }
  return {
    ...list,
    columns,
    reload,
    filtered,
    filterSummary,
    showFilterSummary,
    displayColumns,
    lockedColumns,
    fieldsWidthConfig,
    tableRows,
    changeColumns,
    changeColumnWidths,
    changeSort,
  };
}

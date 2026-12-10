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
import { type PropType, computed, defineComponent, onScopeDispose } from 'vue';

import { Button, Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useCollectionExecution } from '../../composables/use-collection-execution';
import { useCollectionHistory } from '../../composables/use-collection-history';
import { getCollectionExecution } from '../../services/collection-history';
import {
  collectionMethodLabels,
  collectionTypeLabels,
  formatCollectionTime,
  scheduleLabels,
} from '../../utils/collection';
import {
  createHistoryFilters,
  executionConfiguration,
  executionStatusLabels,
  formatExecutionDuration,
  hostErrorTypeMessage,
  taskColumnMinWidth,
} from '../../utils/collection-history';
import CollectionExecutionStatus from './collection-execution-status';
import CollectionListPanel from './collection-list-panel';

import type { SelectionRange } from '../../types';
import type { CollectionPayload } from '../../types/collection';
import type {
  CollectionColumnFilterOptions,
  CollectionExecution,
  CollectionHistoryFilters,
  CollectionResultSelection,
  CollectionTaskColumn,
} from '../../types/collection-history';
import type { TableProps } from '@blueking/tdesign-ui';

import './collection-history.scss';

// 有专属插槽的字段，其余字段按列类型渲染；用 Map 避免后端字段命中原型属性
const taskColumnSlots = new Map<string, string>([
  ['execution_status', 'status'],
  ['hosts', 'targets'],
  ['target_count', 'targets'],
  ['task_name', 'name'],
]);

export default defineComponent({
  name: 'CollectionHistory',
  props: {
    bizId: { type: Number, required: true },
    filters: { type: Object as PropType<CollectionHistoryFilters>, required: true },
    range: { type: Array as unknown as PropType<SelectionRange>, required: true },
    // 表格列筛选候选项由采集配置 meta 下发
    filterOptions: {
      type: Object as PropType<CollectionColumnFilterOptions>,
      default: (): CollectionColumnFilterOptions => ({}),
    },
    rangeError: { type: String, default: '' },
    // 按任务 ID 筛选时的任务名，用于筛选面板回显
    taskName: { type: String, default: '' },
    revision: { type: Number, required: true },
    // 每次查询重新解析时间表达式，使「近 N 分钟/小时」取最新边界
    resolveRange: { type: Function as PropType<() => SelectionRange>, default: undefined },
    timezone: { type: String, required: true },
    readonly: { type: Boolean, default: false },
  },
  emits: {
    change: (_value: CollectionHistoryFilters) => true,
    created: () => true,
    result: (_value: CollectionResultSelection, _newPage: boolean) => true,
    busy: (_value: boolean) => true,
    share: (_value?: CollectionResultSelection | null) => true,
    prefill: (_value: Omit<CollectionPayload, 'bk_biz_id'>) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const h = useCollectionHistory({
      bizId: computed(() => props.bizId),
      filters: computed(() => props.filters),
      range: computed(() => props.range),
      revision: computed(() => props.revision),
      resolveRange: () => props.resolveRange?.(),
      taskName: computed(() => props.taskName),
    });
    const c = useCollectionExecution({
      bizId: computed(() => props.bizId),
      readonly: computed(() => props.readonly),
      revision: computed(() => props.revision),
      onUpdated: () => {
        Message({ theme: 'success', message: t('终止请求已提交') });
        h.refresh();
      },
      onCreated: () => {
        Message({ theme: 'success', message: t('采集任务已创建') });
        emit('created');
      },
    });
    // 回填需要执行配置快照，列表行不带配置，单独拉取后交给上层打开新建采集
    let prefillController: AbortController | undefined;
    async function prefill(execution: CollectionExecution) {
      c.dismissAction();
      prefillController?.abort();
      const current = new AbortController();
      prefillController = current;
      try {
        const snapshot = await getCollectionExecution(props.bizId, execution, current.signal);
        if (current.signal.aborted) return;
        emit('prefill', executionConfiguration(snapshot));
      } catch (e) {
        if (!current.signal.aborted)
          Message({ theme: 'error', message: (e as Error)?.message || t('配置快照加载失败，请重试') });
      }
    }
    onScopeDispose(() => prefillController?.abort());
    function reset() {
      emit('change', createHistoryFilters());
    }
    return { t, h, c, prefill, reset };
  },
  render() {
    const { h, c } = this;
    // meta 未下发状态筛选项时沿用本地枚举兜底
    const statusFilters =
      this.filterOptions.execution_status || Object.keys(executionStatusLabels).filter(status => status !== 'outdate');
    // 已知业务字段保留原有渲染形态，其余按列类型兜底
    const renderTaskCell = (column: CollectionTaskColumn, row: CollectionExecution) => {
      const value = (row as unknown as Record<string, unknown>)[column.field];
      if (column.field === 'collection_type') return collectionTypeLabels[row.collection_type] || '--';
      if (column.field === 'collection_method') return collectionMethodLabels[row.collection_method] || '--';
      if (column.field === 'schedule_type') return this.t(scheduleLabels[row.schedule_type]);
      if (column.type === 'datetime') return formatCollectionTime(typeof value === 'number' ? value : 0, this.timezone);
      if (column.type === 'duration') return formatExecutionDuration(typeof value === 'number' ? value : null);
      return value === null || value === undefined || value === '' ? '--' : String(value);
    };
    const baseColumns: TableProps['columns'] = [
      ...h.columns.value.map<NonNullable<TableProps['columns']>[number]>(column => {
        // 初始列宽优先取缓存值，minWidth 作为拖拽下限
        const minWidth = taskColumnMinWidth(column);
        const width = h.fieldsWidthConfig.value[column.field] || minWidth;
        return {
          colKey: column.field,
          title: column.name || column.field,
          width,
          minWidth,
          resizable: true,
          ellipsis: column.type === 'text',
          // 任务名称吸附在最左侧；固定列需排在列首，故同时调整列顺序
          ...(column.field === 'task_name' || column.field === 'id' ? { fixed: 'left' as const } : {}),
          cell:
            taskColumnSlots.get(column.field) || ((_, { row }) => renderTaskCell(column, row as CollectionExecution)),
          ...(column.field === 'collection_method'
            ? {
                filter: {
                  type: 'multiple',
                  resetValue: [],
                  showConfirmAndReset: true,
                  list: (this.filterOptions.collection_method || []).map(value => ({
                    value,
                    label: collectionMethodLabels[value] || value,
                  })),
                },
              }
            : {}),
          ...(column.field === 'collection_type'
            ? {
                filter: {
                  type: 'multiple',
                  resetValue: [],
                  showConfirmAndReset: true,
                  list: (this.filterOptions.collection_type || []).map(value => ({
                    value,
                    label: collectionTypeLabels[value] || value,
                  })),
                },
              }
            : {}),
          ...(column.field === 'schedule_type'
            ? {
                filter: {
                  type: 'multiple',
                  resetValue: [],
                  showConfirmAndReset: true,
                  list: Object.keys(scheduleLabels).map(value => ({ value, label: this.t(scheduleLabels[value]) })),
                },
              }
            : {}),
          ...(column.field === 'started_at' || column.field === 'finished_at' ? { sorter: true } : {}),
          ...(column.field === 'execution_status'
            ? {
                filter: {
                  type: 'multiple',
                  resetValue: [],
                  showConfirmAndReset: true,
                  list: statusFilters.map(value => ({
                    value,
                    label: this.t(executionStatusLabels[value] || value),
                  })),
                },
              }
            : {}),
        };
      }),
      {
        colKey: 'operations',
        title: this.t('操作'),
        width: 150,
        fixed: 'right',
        resizable: false,
        cell: 'operations',
      },
    ];
    // id 与任务名称吸附在最左侧；id 列只在接口下发时才前置，回退列没有该字段
    const idColumn = baseColumns.find(column => column.colKey === 'id');
    const taskNameColumn = baseColumns.find(column => column.colKey === 'task_name');
    const columns = taskNameColumn
      ? [
          ...(idColumn ? [idColumn] : []),
          taskNameColumn,
          ...baseColumns.filter(column => column !== taskNameColumn && column !== idColumn),
        ]
      : baseColumns;
    return (
      <CollectionListPanel
        filterValue={{
          collection_method: this.filters.collection_method,
          collection_type: this.filters.collection_type,
          execution_status: this.filters.status,
          schedule_type: this.filters.schedule_types,
        }}
        bizId={this.bizId}
        checkedColumns={h.displayColumns.value}
        columns={columns}
        data={h.tableRows.value}
        error={h.error.value}
        execution={c}
        filtered={h.filtered.value}
        filters={this.filters}
        filterSummary={h.filterSummary.value}
        hasMore={h.hasMore.value}
        loading={h.loading.value}
        loadMore={h.loadMore}
        loadMoreTip='加载下一批任务执行记录'
        lockedColumns={h.lockedColumns.value}
        range={this.range}
        rangeError={this.rangeError}
        readonly={this.readonly}
        reload={h.refresh}
        reloadTip='重新加载采集任务历史'
        reset={this.reset}
        rowCount={h.rows.value.length}
        rowKey='executionKey'
        scrollContainer={h.scrollContainer}
        scrollLoad={h.loadVisiblePage}
        showFilterSummary={h.showFilterSummary.value}
        taskName={this.taskName}
        timezone={this.timezone}
        total={h.total.value}
        onBusy={value => this.$emit('busy', value)}
        onChange={value => this.$emit('change', value)}
        onColumnsChange={h.changeColumns}
        onCreated={() => this.$emit('created')}
        onFilterChange={value =>
          this.$emit('change', {
            ...this.filters,
            collection_method: (value.collection_method as string[]) || [],
            collection_type: (value.collection_type as string[]) || [],
            status: (value.execution_status as string[]) || [],
            schedule_types: (value.schedule_type as string[]) || [],
          })
        }
        onPrefill={this.prefill}
        onRefresh={h.refresh}
        onRenamed={h.refresh}
        onResizeChange={h.changeColumnWidths}
        onResult={(value, newPage) => this.$emit('result', value, newPage)}
        onShare={value => this.$emit('share', value)}
        onSortChange={h.changeSort}
      >
        {{
          name: ({ row }: { row: CollectionExecution }) => (
            <span
              class='collection-history-task-name'
              v-tippy={this.t('查看本次任务执行详情')}
              onClick={() => c.open(row)}
            >
              <span>{row.task_name}</span>
            </span>
          ),
          targets: ({ row }: { row: CollectionExecution }) => (
            <span v-tippy={{ content: (row.hosts || []).map(host => host.ip).join('，'), allowHTML: false }}>
              {this.t('共 {n} 台主机', { n: row.target_count ?? row.hosts?.length ?? 0 })}
            </span>
          ),
          status: ({ row }: { row: CollectionExecution }) => {
            const message = hostErrorTypeMessage(row.error_type);
            return (
              <CollectionExecutionStatus
                message={message ? this.t(message) : ''}
                status={row.execution_status}
              />
            );
          },
          operations: ({ row }: { row: CollectionExecution }) => (
            <div class='collection-row-actions'>
              <span v-tippy={this.t('查看本次任务执行详情')}>
                <Button
                  theme='primary'
                  text
                  onClick={() => c.open(row)}
                >
                  {this.t('执行详情')}
                </Button>
              </span>
              <span
                v-tippy={this.t(
                  this.readonly
                    ? '暂无采集操作权限'
                    : row.execution_status === 'running'
                      ? '仅终止本次采集，保留原有执行计划'
                      : '使用历史配置重新执行本次采集'
                )}
              >
                <Button
                  disabled={this.readonly || c.busy.value}
                  theme='primary'
                  text
                  onClick={() => c.requestAction(row.execution_status === 'running' ? 'cancel' : 'rerun', row)}
                >
                  {this.t(row.execution_status === 'running' ? '终止' : '重新执行')}
                </Button>
              </span>
            </div>
          ),
        }}
      </CollectionListPanel>
    );
  },
});

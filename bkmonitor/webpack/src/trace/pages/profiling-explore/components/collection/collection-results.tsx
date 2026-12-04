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

import { type PropType, computed, defineComponent, nextTick, onScopeDispose, shallowRef, watch } from 'vue';

import { type TableProps, PrimaryTable } from '@blueking/tdesign-ui';
import { Alert, Button, Dialog, Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useCollectionExecution } from '../../composables/use-collection-execution';
import { useCollectionResults } from '../../composables/use-collection-results';
import { collectionTypeLabels, formatCollectionTime } from '../../utils/collection';
import {
  createHistoryFilters,
  formatExecutionDuration,
  hostColumnMinWidths,
  hostErrorTypeMessage,
  resultStatusLabels,
} from '../../utils/collection-history';
import {
  canViewHostResult,
  resultExecutionKey,
  resultRowKey,
  resultSelection,
  resultUnavailableReason,
} from '../../utils/collection-results';
import { createViewState } from '../../utils/query';
import emptyIllustration from './assets/collection-results-empty.svg';
import CollectionExecutionAction from './collection-execution-action';
import CollectionExecutionDetail from './collection-execution-detail';
import CollectionExecutionStatus from './collection-execution-status';
import CollectionFilters from './collection-filters';
import CollectionResultDetail from './collection-result-detail';
import EmptyStatus from '@/components/empty-status/empty-status';
import { useTableColumnsCache } from '@/hooks/use-table-columns-cache';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { SelectionRange } from '../../types';
import type { CollectionQueryState } from '../../types/collection';
import type {
  CollectionColumnFilterOptions,
  CollectionExecutionColumn,
  CollectionResultSelection,
} from '../../types/collection-history';
import type { CollectionHostResult, CollectionResultsState } from '../../types/collection-results';

import './collection-history.scss';
import './collection-results.scss';

const skeletonRows = Array.from({ length: 10 }, (_, index) => ({ resultKey: `loading-${index}` }));

/** 表格固定配置项（表头吸顶、横向滚动条吸底），滚动容器为结果列表 .collection-history-scroll */
const resultsTableAffixed = { container: '.collection-history-scroll' };

// 表格追加的操作列 key
const operationField = 'row-operation';

// 结果列表默认展示列，其余列可在列设置中开启；用户调整后走本地缓存
const defaultResultFields = ['ip', 'processes', 'collection_type', 'started_at', 'task', 'status', operationField];

// 结果列表显示列与列宽的本地缓存 key；执行范围的列由后端下发，与默认列表分开存储
const resultColumnsStorageKey = 'trace_profiling_collection_result_columns';
const executionResultColumnsStorageKey = 'trace_profiling_collection_execution_result_columns';

// 列表存在过渡态行时静默刷新的间隔，静默刷新不展示 loading
const SILENT_REFRESH_INTERVAL = 5000;
// 同一列表连续静默刷新的上限：采集时长最长 300s（60 轮），结束后还会进入 parsing，
// 取 90 轮（450s）覆盖整段过渡态，避免采集未结束就停止轮询
const SILENT_REFRESH_LIMIT = 90;
// 需要轮询刷新的过渡态：采集中、解析中；到终态后停止
const pendingResultStatuses = ['running', 'parsing'];

export default defineComponent({
  name: 'CollectionResults',
  props: {
    bizId: { type: Number, required: true },
    state: { type: Object as PropType<CollectionResultsState>, required: true },
    selection: { type: Object as PropType<CollectionResultSelection>, default: null },
    range: { type: Array as unknown as PropType<SelectionRange>, default: null },
    rangeError: { type: String, default: '' },
    revision: { type: Number, required: true },
    // 每次查询重新解析时间表达式，使「近 N 分钟/小时」取最新边界
    resolveRange: { type: Function as PropType<() => SelectionRange>, default: undefined },
    timezone: { type: String, required: true },
    readonly: Boolean,
    // 表格列筛选候选项由采集配置 meta 下发
    filterOptions: {
      type: Object as PropType<CollectionColumnFilterOptions>,
      default: (): CollectionColumnFilterOptions => ({}),
    },
  },
  emits: {
    change: (_value: Partial<CollectionQueryState>) => true,
    created: () => true,
    create: () => true,
    share: (_value?: CollectionResultSelection | null) => true,
    result: (_value: CollectionResultSelection, _newPage: boolean) => true,
    busy: (_value: boolean) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const scrollContainer = shallowRef<HTMLElement>();
    const h = useCollectionResults({
      bizId: computed(() => props.bizId),
      state: computed(() => props.state),
      range: computed(() => props.range),
      revision: computed(() => props.revision),
      readonly: computed(() => props.readonly),
      resolveRange: () => props.resolveRange?.(),
      onCreated: () => emit('created'),
    });
    const c = useCollectionExecution({
      bizId: computed(() => props.bizId),
      readonly: computed(() => props.readonly),
      revision: computed(() => props.revision),
      onUpdated: h.refresh,
      onCreated: () => {
        Message({ theme: 'success', message: t('采集任务已创建') });
        emit('created');
      },
    });
    // 执行范围下优先使用后端下发的列定义，缺省时沿用固定列
    const hostColumns = computed(() => (props.state.execution ? h.hostColumns.value : null));
    // 当前模式的可用列 key：业务列 + 表格追加的操作列
    const columnKeys = computed(() =>
      hostColumns.value?.length
        ? [...hostColumns.value.map(column => column.field), operationField]
        : defaultResultFields
    );
    // 锁定列：目标 IP 是查看结果的入口，操作列承载行操作，列设置中置灰且始终显示
    const lockedColumns = computed(() => ['ip', operationField].filter(field => columnKeys.value.includes(field)));
    // 显示列与列宽按列表模式分别缓存，执行范围未返回后端列前不写默认列
    const { storageColumns, fieldsWidthConfig } = useTableColumnsCache({
      storageKey: () => (props.state.execution ? executionResultColumnsStorageKey : resultColumnsStorageKey),
      defaultColumns: () => (props.state.execution ? [] : defaultResultFields),
      validColumnKeys: () => columnKeys.value,
    });
    // 列设置显示列：过滤已下线的列，未配置或全部下线时按当前可用列展示，并补回锁定列
    const displayColumns = computed(() => {
      const valid = new Set(columnKeys.value);
      const cached = storageColumns.value.filter(field => valid.has(field));
      return [...new Set([...(cached.length ? cached : columnKeys.value), ...lockedColumns.value])];
    });
    // 列设置关闭时回写显示列，已下线的列不进入缓存
    function changeColumns(value: string[]) {
      const valid = new Set(columnKeys.value);
      storageColumns.value = [...new Set([...value.filter(field => valid.has(field)), ...lockedColumns.value])];
    }
    // 列宽拖拽后回写缓存
    function changeColumnWidths(value: Record<string, number>) {
      fieldsWidthConfig.value = value;
    }
    const tableRows = computed(() => h.records.value.map(row => ({ ...row, resultKey: resultRowKey(row) })));
    const selectedRow = computed(() =>
      h.records.value.find(
        row =>
          props.selection?.scope === 'host' &&
          row.bk_host_id === props.selection.bk_host_id &&
          row.scheduled_at === props.selection.scheduled_at &&
          row.task.schedule_type === props.selection.schedule_type &&
          row.task.task_id === props.selection.task_id
      )
    );
    const filtered = computed(() => {
      const value = props.state.filters;
      return !!(
        value.ips.length ||
        value.task_name ||
        value.process_names.length ||
        value.process_pids.length ||
        value.collection_type.length ||
        value.status.length
      );
    });
    // 执行范围的条件在筛选器中回填展示：列表仍按执行详情查询，条件只在展示层叠加，
    // 用户改动任一条件即由 patch 退出执行范围并按新条件查询
    const displayFilters = computed(() => {
      const execution = props.state.execution;
      if (!execution) return props.state.filters;
      const detail = h.executionDetail.value;
      const ip =
        props.selection?.scope === 'host'
          ? detail?.hosts.find(host => host.bk_host_id === props.selection.bk_host_id)?.ip
          : '';
      return {
        ...props.state.filters,
        task_id: execution.task_id ?? null,
        task_name: execution.task_id ? '' : detail?.task_name || '',
        ips: ip ? [ip] : props.state.filters.ips,
      };
    });
    // 按任务 ID 筛选时用于任务下拉回显的任务名：执行详情返回后记住，退出执行范围仍按 ID 筛选就继续回显，清除任务 ID 后丢弃
    const historyTaskName = shallowRef('');
    watch(
      () => [displayFilters.value.task_id, h.executionDetail.value?.task_name || ''] as const,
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
      const value = props.state.filters;
      // 按任务 ID 筛选时优先展示执行详情回填的任务名，取不到才退化为 ID
      const taskName = value.task_id ? historyTaskName.value || String(value.task_id) : value.task_name;
      append('IP', value.ips);
      append(t('任务'), taskName ? [taskName] : []);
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
      () => !!filterSummary.value && h.total.value !== null && !!h.records.value.length
    );
    // 失败信息弹窗的数据来源：当前行主机结果
    const diagnosis = shallowRef<CollectionHostResult | null>(null);
    function patch(value: Partial<CollectionResultsState>) {
      // 筛选实际变化即退出执行范围；否则刷新仍会请求本次执行详情，列表不会按新条件变化。
      // 执行范围的条件由 displayFilters 回填，比较基准必须是展示条件，否则清空筛选会被判定为无变化
      const exitScope =
        !!props.state.execution &&
        !!value.filters &&
        JSON.stringify(value.filters) !== JSON.stringify(displayFilters.value);
      emit('change', {
        ...(exitScope ? { result: null } : {}),
        results: { ...props.state, ...value, ...(exitScope ? { execution: null } : {}) },
      });
    }
    function open(row: CollectionHostResult) {
      if (!canViewHostResult(row)) return;
      emit('change', {
        result: resultSelection(row),
        results: { ...props.state, dataType: '', view: createViewState() },
      });
    }
    function openExecution(row: CollectionHostResult) {
      c.open({ ...resultExecutionKey(row), task_name: row.task.name, execution_status: 'unknown' });
    }
    function loadVisiblePage() {
      const element = scrollContainer.value;
      if (element && !h.error.value && element.scrollHeight - element.scrollTop - element.clientHeight < 80)
        h.loadMore();
    }
    function reset() {
      patch({ filters: createHistoryFilters() });
    }
    function reload() {
      if (h.records.value.length) h.loadMore();
      else h.refresh();
    }
    // 列表存在采集中/解析中的行时静默轮询刷新，不展示 loading；
    // 同一列表刷新 SILENT_REFRESH_LIMIT 次仍处于过渡态则视为超时并停止
    const hasPendingResult = computed(() => h.records.value.some(row => pendingResultStatuses.includes(row.status)));
    let silentRefreshCount = 0;
    let silentRefreshStopped = false;
    let silentRefreshTimer: null | ReturnType<typeof setTimeout> = null;
    function stopSilentRefresh() {
      if (!silentRefreshTimer) return;
      clearTimeout(silentRefreshTimer);
      silentRefreshTimer = null;
    }
    function scheduleSilentRefresh() {
      if (silentRefreshStopped) return;
      stopSilentRefresh();
      // 主动加载中、查询失败、提交操作中、无过渡态行或已达刷新上限时不再轮询
      if (h.loading.value || h.error.value || h.busy.value || !hasPendingResult.value) return;
      if (silentRefreshCount >= SILENT_REFRESH_LIMIT) return;
      silentRefreshTimer = setTimeout(async () => {
        silentRefreshTimer = null;
        if (silentRefreshStopped) return;
        silentRefreshCount += 1;
        await h.silentRefresh();
        if (silentRefreshStopped) return;
        // 过渡态行消失时 watch 会结束轮询，这里负责继续下一轮
        scheduleSilentRefresh();
      }, SILENT_REFRESH_INTERVAL);
    }
    watch(
      [h.loading, h.error, h.busy, hasPendingResult],
      () => {
        // 重新查询会先清空列表，此时重新计时；加载更多不重置，避免同一列表超时后又被续期
        if (!h.records.value.length || !hasPendingResult.value) silentRefreshCount = 0;
        scheduleSilentRefresh();
      },
      { immediate: true }
    );
    onScopeDispose(() => {
      silentRefreshStopped = true;
      stopSilentRefresh();
    });
    watch([h.loading, h.hasMore], () => {
      nextTick(() => loadVisiblePage());
    });
    // 执行详情内重新采集的提交状态也纳入 busy，避免提交期间触发自动刷新；
    // 详情关闭后不再计入，防止卸载时漏发复位导致 busy 卡住
    const executionBusy = shallowRef(false);
    watch(
      [h.loading, h.busy, c.loading, c.busy, c.selected, executionBusy],
      () =>
        emit(
          'busy',
          h.loading.value ||
            h.busy.value ||
            c.loading.value ||
            c.busy.value ||
            (!!c.selected.value && executionBusy.value)
        ),
      { immediate: true }
    );
    return {
      t,
      h,
      c,
      hostColumns,
      displayColumns,
      lockedColumns,
      fieldsWidthConfig,
      tableRows,
      selectedRow,
      filtered,
      displayFilters,
      historyTaskName,
      filterSummary,
      showFilterSummary,
      scrollContainer,
      executionBusy,
      diagnosis,
      patch,
      open,
      openExecution,
      loadVisiblePage,
      reset,
      reload,
      changeColumns,
      changeColumnWidths,
    };
  },
  render() {
    const { h, c } = this;
    const showSkeleton = h.loading.value && !h.records.value.length;
    const resultLink = (row: CollectionHostResult, text: string) => (
      <span v-tippy={this.t(canViewHostResult(row) ? '查看当前主机的采集结果' : resultUnavailableReason(row))}>
        <Button
          disabled={!canViewHostResult(row)}
          theme='primary'
          text
          onClick={() => this.open(row)}
        >
          {text}
        </Button>
      </span>
    );
    const renderProcesses = (row: CollectionHostResult) => (
      <span
        class='collection-result-processes'
        v-overflow-tips={{
          content: row.processes.map(item => `${item.process_name} (${item.pid})`).join('，'),
          placement: 'top',
        }}
      >
        {row.processes.map(item => `${item.process_name} (${item.pid})`).join('，') || '--'}
      </span>
    );
    const renderFailureStatus = (row: CollectionHostResult) => {
      const message = failureMessage(row);
      return (
        <CollectionExecutionStatus
          v-slots={{
            message: () => (
              <>
                <span>{message}</span>
                {!!row.message && [
                  '，',
                  <Button
                    key='view-detail'
                    theme='primary'
                    text
                    onClick={() => {
                      this.diagnosis = row;
                    }}
                  >
                    {this.t('查看详情')}
                  </Button>,
                ]}
              </>
            ),
          }}
          message={message}
          status={row.status}
          result
        />
      );
    };
    // 执行范围下优先使用后端下发的列定义，缺省时沿用固定列
    const hostColumns = this.hostColumns;
    // 结果列表使用结果侧状态文案，含解析中，与采集任务历史的文案区分
    const statusFilter = {
      type: 'multiple' as const,
      resetValue: [],
      showConfirmAndReset: true,
      list: Object.keys(resultStatusLabels)
        .filter(key => key !== 'parsing')
        .map(value => ({ value, label: this.t(resultStatusLabels[value]) })),
    };
    // 采集类型列筛选项来自采集配置 meta，label 复用展示名
    const labelFilter = (values: string[], labels: Record<string, string>) => ({
      type: 'multiple' as const,
      resetValue: [],
      showConfirmAndReset: true,
      list: values.map(value => ({ value, label: labels[value] || value })),
    });
    // 状态列 hover 提示：已取消取后端下发的 message，其余只按 error_type 命中枚举取文案
    const failureMessage = (row: CollectionHostResult): string => {
      if (row.status === 'cancelled') return row.message || '';
      const message = hostErrorTypeMessage(row.error_type);
      return message ? this.t(message) : row.status === 'failed' ? this.t('采集失败') : '';
    };
    const renderHostCell = (column: CollectionExecutionColumn, row: CollectionHostResult) => {
      const value = (row as unknown as Record<string, unknown>)[column.field];
      // ip 列保留点击查看主机结果的交互，其余按后端下发的列类型渲染
      if (column.field === 'ip') return resultLink(row, String(value ?? '--'));
      if (column.type === 'process_list') return renderProcesses(row);
      if (column.type === 'status') return renderFailureStatus(row);
      if (column.type === 'datetime') return value ? formatCollectionTime(value as number, this.timezone) : '--';
      if (column.type === 'duration') return formatExecutionDuration(typeof value === 'number' ? value : null);
      return value ? String(value) : '--';
    };
    const baseColumns: TableProps['columns'] = hostColumns?.length
      ? [
          ...hostColumns.map<NonNullable<TableProps['columns']>[number]>(column => ({
            colKey: column.field,
            title: column.name,
            minWidth: hostColumnMinWidths[column.type],
            cell: (_, { row }) => renderHostCell(column, row as CollectionHostResult),
            // 后端下发的状态列同样提供列筛选，与固定列保持一致
            ...(column.type === 'status' ? { sorter: true, filter: statusFilter } : {}),
            ...(column.field === 'collection_type'
              ? {
                  filter: labelFilter(
                    this.filterOptions.collection_type || [],
                    collectionTypeLabels as Record<string, string>
                  ),
                }
              : {}),
            ...(column.type === 'text' ? { ellipsis: true } : {}),
          })),
          { colKey: operationField, title: this.t('操作'), width: 176, fixed: 'right', cell: 'operations' },
        ]
      : [
          { colKey: 'ip', title: this.t('目标 IP'), minWidth: 160, cell: 'ip' },
          { colKey: 'processes', title: this.t('采集进程'), minWidth: 180, cell: 'processes' },
          {
            colKey: 'collection_type',
            title: this.t('采集类型'),
            minWidth: 150,
            filter: labelFilter(
              this.filterOptions.collection_type || [],
              collectionTypeLabels as Record<string, string>
            ),
            cell: (_, { row }) => collectionTypeLabels[row.collection_type] || '--',
          },
          {
            colKey: 'started_at',
            title: this.t('采集时间'),
            width: 190,
            cell: (_, { row }) => formatCollectionTime(row.started_at, this.timezone),
          },
          { colKey: 'task', title: this.t('采集任务名'), minWidth: 220, cell: 'task' },
          {
            colKey: 'status',
            title: this.t('状态'),
            width: 130,
            filter: statusFilter,
            cell: (_, { row }) => renderFailureStatus(row),
          },
          { colKey: operationField, title: this.t('操作'), width: 176, fixed: 'right', cell: 'operations' },
        ];
    // 列宽优先取本地缓存值
    const columnWidths = this.fieldsWidthConfig;
    const columns: TableProps['columns'] = baseColumns.map<NonNullable<TableProps['columns']>[number]>(column => {
      const width = column.colKey === undefined ? undefined : columnWidths[String(column.colKey)];
      return width ? { ...column, width } : column;
    });
    return (
      <section class='collection-tab-panel collection-history-panel collection-results-panel'>
        <CollectionFilters
          bizId={this.bizId}
          filters={this.displayFilters}
          range={this.range}
          taskName={this.historyTaskName}
          autoQuery
          onChange={filters => this.patch({ filters })}
          onRefresh={h.refresh}
        />
        {this.rangeError && (
          <Alert
            theme='danger'
            title={this.rangeError}
          />
        )}
        <div
          ref='scrollContainer'
          class='collection-history-scroll'
          aria-busy={h.loading.value}
          onScroll={this.loadVisiblePage}
        >
          <PrimaryTable
            bkUiSettings={{
              checked: this.displayColumns,
              disabled: this.lockedColumns,
              rowSize: 'mini',
            }}
            columns={columns.map(column =>
              showSkeleton
                ? {
                    ...column,
                    cell: (render, { rowIndex }) =>
                      render(TraceCellSkeleton, { field: column.colKey, index: rowIndex }),
                  }
                : column
            )}
            filterValue={{
              collection_type: this.state.filters.collection_type,
              status: this.state.filters.status,
            }}
            data={showSkeleton ? skeletonRows : this.tableRows}
            // 常关内置筛选结果行：筛选结果统一由 firstFullRow 渲染，空态仍由 empty 插槽接管
            filterRow={() => null}
            headerAffixedTop={resultsTableAffixed}
            horizontalScrollAffixedBottom={resultsTableAffixed}
            hover={!showSkeleton}
            needCustomScroll={false}
            resizable={true}
            rowKey='resultKey'
            size='small'
            onBkUiSettingsChange={value => this.changeColumns(value.columns)}
            onColumnResizeChange={context => this.changeColumnWidths(context.columnsWidth)}
            onFilterChange={value =>
              this.patch({
                filters: {
                  ...this.displayFilters,
                  collection_type: (value.collection_type || []) as string[],
                  status: (value.status || []) as string[],
                },
              })
            }
          >
            {{
              // 面板筛选与列筛选统一在这里汇总，覆盖表格内置的筛选结果行
              firstFullRow: () =>
                this.showFilterSummary ? (
                  <div class='t-table__row-filter-inner'>
                    <div class='t-table__filter-result'>
                      <span>
                        {this.t('搜索“{result}”，找到 {count} 条结果', {
                          result: this.filterSummary,
                          count: this.h.total.value ?? 0,
                        })}
                      </span>
                      <Button
                        theme='primary'
                        text
                        onClick={this.reset}
                      >
                        {this.t('清空筛选')}
                      </Button>
                    </div>
                  </div>
                ) : null,
              empty: () => {
                if (this.rangeError) return null;
                const error = h.error.value;
                // 请求失败与筛选无结果统一在空态中展示
                const type = error ? '500' : this.filtered ? 'search-empty' : 'empty';
                const custom = type === 'empty';
                return (
                  <EmptyStatus
                    class='collection-results-empty'
                    textMap={{ empty: '', 500: error || this.t('数据获取异常') }}
                    type={type}
                    onOperation={error ? this.reload : this.reset}
                  >
                    {{
                      type: custom
                        ? () => (
                            <img
                              class='empty-image'
                              alt=''
                              src={emptyIllustration}
                            />
                          )
                        : undefined,
                      default: custom
                        ? () => (
                            <>
                              <h3>{this.t('暂无采集结果')}</h3>
                              <p>{this.t('请前往任务管理新建采集任务')}</p>
                              <Button
                                v-tippy={this.t(this.readonly ? '暂无采集操作权限' : '新建 Profiling 采集任务')}
                                disabled={this.readonly}
                                theme='primary'
                                outline
                                onClick={() => this.$emit('create')}
                              >
                                {this.t('去新建任务')}
                              </Button>
                            </>
                          )
                        : undefined,
                    }}
                  </EmptyStatus>
                );
              },
              ip: ({ row }: { row: CollectionHostResult }) => resultLink(row, row.ip),
              processes: ({ row }: { row: CollectionHostResult }) => renderProcesses(row),
              task: ({ row }: { row: CollectionHostResult }) => (
                <span
                  class='task-name-button'
                  v-tippy={this.t('查看本次任务执行详情')}
                  onClick={() => this.openExecution(row)}
                >
                  {row.task.name}
                </span>
              ),
              operations: ({ row }: { row: CollectionHostResult }) => (
                <div class='collection-row-actions'>
                  {resultLink(row, this.t('查看详情'))}
                  <span
                    v-tippy={this.t(
                      this.readonly
                        ? '暂无采集操作权限'
                        : h.busy.value
                          ? '正在提交采集任务'
                          : row.status === 'running'
                            ? '采集中，暂不能重新采集'
                            : '使用历史配置重新采集当前主机'
                    )}
                  >
                    <Button
                      disabled={this.readonly || h.busy.value || row.status === 'running'}
                      theme='primary'
                      text
                      onClick={() => h.requestRerun(row)}
                    >
                      {this.t('重新采集')}
                    </Button>
                  </span>
                </div>
              ),
            }}
          </PrimaryTable>
          {/* 已有数据时追加加载失败，表格保留数据，仅保留重试入口 */}
          {!!h.error.value && !!h.records.value.length && (
            <div class='collection-history-error'>
              <Button
                v-tippy={this.t('重新加载采集结果')}
                onClick={this.reload}
              >
                {this.t('重试')}
              </Button>
            </div>
          )}
          {!!h.records.value.length && (
            <div class='collection-history-more'>
              {h.hasMore.value ? (
                <Button
                  v-tippy={this.t('加载下一批采集结果')}
                  loading={h.loading.value}
                  theme='primary'
                  text
                  onClick={h.loadMore}
                >
                  {this.t('加载更多')}
                </Button>
              ) : (
                this.t('已加载全部记录')
              )}
            </div>
          )}
        </div>
        <CollectionResultDetail
          bizId={this.bizId}
          busy={h.busy.value}
          readonly={this.readonly}
          selection={this.selection}
          show={this.selection?.scope === 'host'}
          source={this.selectedRow}
          state={this.state}
          timezone={this.timezone}
          onChange={this.patch}
          onClose={() => this.$emit('change', { result: null })}
          onExecution={this.openExecution}
          onRerun={h.requestRerun}
          onShare={() => this.$emit('share')}
        />
        <CollectionExecutionDetail
          bizId={this.bizId}
          controller={c}
          readonly={this.readonly}
          show={!!c.selected.value}
          timezone={this.timezone}
          onBusy={value => {
            this.executionBusy = value;
          }}
          onClose={c.close}
          onCreated={() => this.$emit('created')}
          onResult={value => {
            // 仅表头「查看全部结果」走此分支，行为保持为切到执行范围的结果列表
            c.close();
            this.$emit('result', value, false);
          }}
          onShare={value => this.$emit('share', value)}
        />
        <CollectionExecutionAction
          controller={c}
          readonly={this.readonly}
        />
        <Dialog
          beforeClose={() => !h.busy.value}
          isShow={!!h.pending.value}
          quickClose={false}
          title={this.t('确认重新采集？')}
          transfer={false}
          onClosed={() => {
            if (!h.busy.value) h.pending.value = null;
          }}
        >
          {{
            default: () => (
              <>
                <p>{h.pending.value?.ip}</p>
                <p>{this.t('仅使用本次执行的历史配置重新采集当前主机，原有执行计划保持不变。')}</p>
                {h.actionError.value && (
                  <Alert
                    theme='danger'
                    title={h.actionError.value}
                  />
                )}
              </>
            ),
            footer: () => (
              <div class='collection-dialog-footer'>
                <Button
                  v-tippy={this.t('确认重新采集当前主机')}
                  disabled={this.readonly}
                  loading={h.busy.value}
                  theme='primary'
                  onClick={h.confirmRerun}
                >
                  {this.t('确定')}
                </Button>
                <Button
                  v-tippy={this.t('取消本次操作')}
                  disabled={h.busy.value}
                  onClick={() => {
                    h.pending.value = null;
                  }}
                >
                  {this.t('取消')}
                </Button>
              </div>
            ),
          }}
        </Dialog>

        <Dialog
          width={640}
          class='collection-error-message-dialog'
          isShow={!!this.diagnosis}
          title={this.t('失败信息')}
          transfer={false}
          onClosed={() => {
            this.diagnosis = null;
          }}
        >
          <p>{this.diagnosis?.ip}</p>
          <pre class='collection-execution-message'>{this.diagnosis?.message || '--'}</pre>
        </Dialog>
      </section>
    );
  },
});

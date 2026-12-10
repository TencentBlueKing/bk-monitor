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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { Alert, Button, Dialog, Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useCollectionExecution } from '../../composables/use-collection-execution';
import { collectionResultOperationField, useCollectionResults } from '../../composables/use-collection-results';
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
  resultSelection,
  resultUnavailableReason,
} from '../../utils/collection-results';
import { createViewState } from '../../utils/query';
import emptyIllustration from './assets/collection-results-empty.svg';
import CollectionExecutionStatus from './collection-execution-status';
import CollectionListPanel from './collection-list-panel';
import CollectionResultDetail from './collection-result-detail';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { SelectionRange } from '../../types';
import type { CollectionQueryState } from '../../types/collection';
import type {
  CollectionColumnFilterOptions,
  CollectionExecutionColumn,
  CollectionResultSelection,
} from '../../types/collection-history';
import type { CollectionHostResult, CollectionResultsState } from '../../types/collection-results';
import type { TableProps } from '@blueking/tdesign-ui';

import './collection-history.scss';
import './collection-results.scss';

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
    const h = useCollectionResults({
      bizId: computed(() => props.bizId),
      state: computed(() => props.state),
      selection: computed(() => props.selection),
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
    function patch(value: Partial<CollectionResultsState>) {
      // 筛选实际变化即退出执行范围；否则刷新仍会请求本次执行详情，列表不会按新条件变化。
      // 执行范围的条件由 displayFilters 回填，比较基准必须是展示条件，否则清空筛选会被判定为无变化
      const exitScope =
        !!props.state.execution &&
        !!value.filters &&
        JSON.stringify(value.filters) !== JSON.stringify(h.displayFilters.value);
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
    function reset() {
      patch({ filters: createHistoryFilters() });
    }
    // 失败信息弹窗的数据来源：当前行主机结果
    const diagnosis = shallowRef<CollectionHostResult | null>(null);
    return { t, h, c, diagnosis, patch, open, openExecution, reset };
  },
  render() {
    const { h, c } = this;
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
          content: (
            <ul class='process-list'>
              {row.processes.map(item => (
                <li
                  key={item.pid}
                  class='process-popover-item'
                >
                  <div class='dot' />
                  <span>{`${item.process_name} (${item.pid})`}</span>
                </li>
              ))}
            </ul>
          ),
          placement: 'top',
          interactive: true,
          theme: 'collection-result-process-popover',
        }}
      >
        {row.processes.map(item => `${item.process_name} (${item.pid})`).join('，') || '--'}
      </span>
    );
    // 状态列 hover 提示：已取消取后端下发的 message，其余只按 error_type 命中枚举取文案
    const failureMessage = (row: CollectionHostResult): string => {
      if (row.status === 'cancelled') return row.message || '';
      const message = hostErrorTypeMessage(row.error_type);
      return message ? this.t(message) : row.status === 'failed' ? this.t('采集失败') : '';
    };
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
    const hostColumns = h.hostColumns.value;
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
          {
            colKey: collectionResultOperationField,
            title: this.t('操作'),
            width: 176,
            fixed: 'right',
            cell: 'operations',
          },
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
          {
            colKey: collectionResultOperationField,
            title: this.t('操作'),
            width: 176,
            fixed: 'right',
            cell: 'operations',
          },
        ];
    // 列宽优先取本地缓存值
    const columnWidths = h.fieldsWidthConfig.value;
    const columns: TableProps['columns'] = baseColumns.map<NonNullable<TableProps['columns']>[number]>(column => {
      const width = column.colKey === undefined ? undefined : columnWidths[String(column.colKey)];
      return width ? { ...column, width } : column;
    });
    return (
      <CollectionListPanel
        filterValue={{
          collection_type: this.state.filters.collection_type,
          status: this.state.filters.status,
        }}
        actionBusy={h.busy.value}
        bizId={this.bizId}
        checkedColumns={h.displayColumns.value}
        columns={columns}
        data={h.tableRows.value}
        error={h.error.value}
        execution={c}
        filtered={h.filtered.value}
        filters={h.displayFilters.value}
        filterSummary={h.filterSummary.value}
        hasMore={h.hasMore.value}
        loading={h.loading.value}
        loadMore={h.loadMore}
        loadMoreTip='加载下一批采集结果'
        lockedColumns={h.lockedColumns.value}
        panelClass='collection-results-panel'
        range={this.range}
        rangeError={this.rangeError}
        readonly={this.readonly}
        reload={h.reload}
        reloadTip='重新加载采集结果'
        reset={this.reset}
        resultNewPage={false}
        rowCount={h.rows.value.length}
        rowKey='resultKey'
        scrollContainer={h.scrollContainer}
        scrollLoad={h.loadVisiblePage}
        showFilterSummary={h.showFilterSummary.value}
        taskName={h.historyTaskName.value}
        timezone={this.timezone}
        total={h.total.value}
        onBusy={value => this.$emit('busy', value)}
        onChange={filters => this.patch({ filters })}
        onColumnsChange={h.changeColumns}
        onCreated={() => this.$emit('created')}
        onFilterChange={value =>
          this.patch({
            filters: {
              ...h.displayFilters.value,
              collection_type: (value.collection_type as string[]) || [],
              status: (value.status as string[]) || [],
            },
          })
        }
        onRefresh={h.refresh}
        onResizeChange={h.changeColumnWidths}
        onResult={(value, newPage) => this.$emit('result', value, newPage)}
        onShare={value => this.$emit('share', value)}
      >
        {{
          empty: () => {
            if (this.rangeError) return null;
            const error = h.error.value;
            // 请求失败与筛选无结果统一在空态中展示
            const type = error ? '500' : h.filtered.value ? 'search-empty' : 'empty';
            const custom = type === 'empty';
            return (
              <EmptyStatus
                class='collection-results-empty'
                textMap={{ empty: '', 500: error || this.t('数据获取异常') }}
                type={type}
                onOperation={error ? h.reload : this.reset}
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
          extra: () => (
            <>
              <CollectionResultDetail
                bizId={this.bizId}
                busy={h.busy.value}
                readonly={this.readonly}
                selection={this.selection}
                show={this.selection?.scope === 'host'}
                source={h.selectedRow.value}
                state={this.state}
                timezone={this.timezone}
                onChange={this.patch}
                onClose={() => this.$emit('change', { result: null })}
                onExecution={this.openExecution}
                onRerun={h.requestRerun}
                onShare={() => this.$emit('share')}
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
            </>
          ),
        }}
      </CollectionListPanel>
    );
  },
});

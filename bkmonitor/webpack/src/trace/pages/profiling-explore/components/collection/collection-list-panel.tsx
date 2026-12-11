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
import { type PropType, type Ref, defineComponent, shallowRef, watch } from 'vue';

import { type TableProps, type TableSort, PrimaryTable } from '@blueking/tdesign-ui';
import { Alert, Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import CollectionExecutionAction from './collection-execution-action';
import CollectionExecutionDetail from './collection-execution-detail';
import CollectionFilters from './collection-filters';
import EmptyStatus from '@/components/empty-status/empty-status';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { UseCollectionExecutionReturn } from '../../composables/use-collection-execution';
import type { SelectionRange } from '../../types';
import type { CollectionPayload } from '../../types/collection';
import type { CollectionHistoryFilters, CollectionResultSelection } from '../../types/collection-history';

import './collection-history.scss';

/** 表格固定配置项（表头吸顶、横向滚动条吸底），滚动容器为列表 .collection-history-scroll */
const tableAffixed = { container: '.collection-history-scroll' };

// 骨架屏占位行数
const skeletonRowCount = 10;

/**
 * 采集任务历史与采集结果共用的列表外壳：
 * 收敛筛选栏、滚动容器、表格通用配置、空态/重试/加载更多与执行详情挂载。
 * 列定义、业务单元格与额外弹窗由各列表通过 props 与插槽注入。
 */
export default defineComponent({
  name: 'CollectionListPanel',
  props: {
    bizId: { type: Number, required: true },
    // 筛选面板展示的条件；执行范围下传回填后的展示条件
    filters: { type: Object as PropType<CollectionHistoryFilters>, required: true },
    // 按任务 ID 筛选时的任务名，用于筛选面板回显
    taskName: { type: String, default: '' },
    range: { type: Array as unknown as PropType<null | SelectionRange>, default: null },
    rangeError: { type: String, default: '' },
    timezone: { type: String, required: true },
    readonly: { type: Boolean, default: false },
    // 列表状态，来自业务列表 hook
    loading: { type: Boolean, default: false },
    error: { type: String, default: '' },
    hasMore: { type: Boolean, default: false },
    rowCount: { type: Number, default: 0 },
    total: { type: Number as PropType<null | number>, default: null },
    filtered: { type: Boolean, default: false },
    filterSummary: { type: String, default: '' },
    showFilterSummary: { type: Boolean, default: false },
    // 列表内的重新采集提交状态，纳入 busy 聚合
    actionBusy: { type: Boolean, default: false },
    // 行操作与执行详情共用的执行记录 controller
    execution: { type: Object as PropType<UseCollectionExecutionReturn>, required: true },
    // 表格配置
    columns: { type: Array as PropType<NonNullable<TableProps['columns']>>, required: true },
    data: { type: Array as PropType<Record<string, unknown>[]>, required: true },
    rowKey: { type: String, required: true },
    filterValue: { type: Object as PropType<Record<string, unknown[]>>, default: () => ({}) },
    // 列设置中勾选的列与置灰的锁定列
    checkedColumns: { type: Array as PropType<string[]>, default: () => [] },
    lockedColumns: { type: Array as PropType<string[]>, default: () => [] },
    // 额外样式类，用于区分列表形态
    panelClass: { type: String, default: '' },
    // 执行详情「查看全部结果」是否需要新开页面
    resultNewPage: { type: Boolean, default: true },
    // 触底加载与重试入口，由业务列表 hook 提供
    scrollContainer: { type: Object as PropType<Ref<HTMLElement | undefined>>, required: true },
    scrollLoad: { type: Function as PropType<() => void>, required: true },
    loadMore: { type: Function as PropType<() => void>, default: undefined },
    reload: { type: Function as PropType<() => void>, default: undefined },
    reset: { type: Function as PropType<() => void>, default: undefined },
    reloadTip: { type: String, default: '重新加载列表' },
    loadMoreTip: { type: String, default: '加载下一批记录' },
  },
  emits: {
    change: (_value: CollectionHistoryFilters) => true,
    columnsChange: (_value: string[]) => true,
    created: () => true,
    busy: (_value: boolean) => true,
    filterChange: (_value: Record<string, unknown>) => true,
    prefill: (_value: Omit<CollectionPayload, 'bk_biz_id'>) => true,
    refresh: () => true,
    renamed: () => true,
    resizeChange: (_value: Record<string, number>) => true,
    result: (_value: CollectionResultSelection, _newPage: boolean) => true,
    share: (_value?: CollectionResultSelection | null) => true,
    sortChange: (_value: TableSort) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    // 执行详情内重新采集的提交状态也纳入 busy，避免提交期间触发自动刷新；
    // 详情关闭后不再计入，防止卸载时漏发复位导致 busy 卡住
    const executionBusy = shallowRef(false);
    watch(
      [
        () => props.loading,
        () => props.actionBusy,
        props.execution.loading,
        props.execution.busy,
        props.execution.selected,
        executionBusy,
      ],
      () =>
        emit(
          'busy',
          props.loading ||
            props.actionBusy ||
            props.execution.loading.value ||
            props.execution.busy.value ||
            (!!props.execution.selected.value && executionBusy.value)
        ),
      { immediate: true }
    );
    const skeletonRows = Array.from({ length: skeletonRowCount }, (_, index) => ({
      [props.rowKey]: `loading-${index}`,
    }));
    return { t, executionBusy, skeletonRows };
  },
  render() {
    const execution = this.execution;
    const showSkeleton = this.loading && !this.rowCount;
    // 骨架屏期间复用真实列结构，只替换单元格渲染
    const columns = showSkeleton
      ? this.columns.map(column => ({
          ...column,
          cell: (render, { rowIndex }) => render(TraceCellSkeleton, { field: column.colKey, index: rowIndex }),
        }))
      : this.columns;
    // extra 挂载在滚动容器之后，供列表追加自有弹窗；其余插槽转交给表格
    const { empty: emptySlot, extra: extraSlot, ...tableSlots } = this.$slots;
    // 面板筛选与列筛选统一在这里汇总，覆盖表格内置的筛选结果行
    const firstFullRow = () =>
      this.showFilterSummary ? (
        <div class='t-table__row-filter-inner'>
          <div class='t-table__filter-result'>
            <span>
              {this.t('搜索“{result}”，找到 {count} 条结果', {
                result: this.filterSummary,
                count: this.total ?? 0,
              })}
            </span>
            <Button
              theme='primary'
              text
              onClick={() => this.reset?.()}
            >
              {this.t('清空筛选')}
            </Button>
          </div>
        </div>
      ) : null;
    // 请求失败与筛选无结果统一在空态中展示；列表可覆盖为自定义空态
    const empty = () => {
      if (emptySlot) return emptySlot();
      const error = this.error;
      return (
        <EmptyStatus
          textMap={{ 500: error || this.t('数据获取异常') }}
          type={error ? '500' : this.filtered ? 'search-empty' : 'empty'}
          onOperation={error ? () => this.reload?.() : () => this.reset?.()}
        />
      );
    };
    return (
      <section class={['collection-tab-panel', 'collection-history-panel', this.panelClass]}>
        <CollectionFilters
          bizId={this.bizId}
          filters={this.filters}
          range={this.range}
          taskName={this.taskName}
          autoQuery
          onChange={value => this.$emit('change', value)}
          onRefresh={() => this.$emit('refresh')}
        />
        {this.rangeError && (
          <Alert
            theme='danger'
            title={this.rangeError}
          />
        )}
        <div
          ref={this.scrollContainer}
          class='collection-history-scroll'
          aria-busy={this.loading}
          onScroll={this.scrollLoad}
        >
          <PrimaryTable
            v-slots={{ ...tableSlots, empty, firstFullRow }}
            bkUiSettings={{
              checked: this.checkedColumns,
              disabled: this.lockedColumns,
              rowSize: 'mini',
            }}
            columns={columns}
            data={showSkeleton ? this.skeletonRows : this.data}
            // 常关内置筛选结果行：筛选结果统一由 firstFullRow 渲染，空态仍由 empty 插槽接管
            filterRow={() => null}
            filterValue={this.filterValue}
            headerAffixedTop={tableAffixed}
            horizontalScrollAffixedBottom={tableAffixed}
            hover={!showSkeleton}
            needCustomScroll={false}
            resizable={true}
            rowKey={this.rowKey}
            size='small'
            onBkUiSettingsChange={value => this.$emit('columnsChange', value.columns)}
            onColumnResizeChange={context => this.$emit('resizeChange', context.columnsWidth)}
            onFilterChange={value => this.$emit('filterChange', value as Record<string, unknown>)}
            onSortChange={value => this.$emit('sortChange', value)}
          />
          {/* 已有数据时追加加载失败，表格保留数据，仅保留重试入口 */}
          {!!this.error && !!this.rowCount && (
            <div class='collection-history-error'>
              <Button
                v-tippy={this.t(this.reloadTip)}
                onClick={() => this.reload?.()}
              >
                {this.t('重试')}
              </Button>
            </div>
          )}
          {!!this.rowCount && (
            <div class='collection-history-more'>
              {this.hasMore ? (
                <Button
                  v-tippy={this.t(this.loadMoreTip)}
                  loading={this.loading}
                  theme='primary'
                  text
                  onClick={() => this.loadMore?.()}
                >
                  {this.t('加载更多')}
                </Button>
              ) : (
                this.t('已加载全部记录')
              )}
            </div>
          )}
        </div>
        {extraSlot?.()}
        <CollectionExecutionDetail
          bizId={this.bizId}
          controller={execution}
          readonly={this.readonly}
          show={!!execution.selected.value}
          timezone={this.timezone}
          onBusy={value => {
            this.executionBusy = value;
          }}
          onClose={execution.close}
          onCreated={() => this.$emit('created')}
          onRenamed={() => this.$emit('renamed')}
          onResult={value => {
            if (!this.resultNewPage) execution.close();
            this.$emit('result', value, this.resultNewPage);
          }}
          onShare={value => this.$emit('share', value)}
        />
        <CollectionExecutionAction
          controller={execution}
          readonly={this.readonly}
          onPrefill={value => this.$emit('prefill', value)}
        />
      </section>
    );
  },
});

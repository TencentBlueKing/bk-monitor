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
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
 * rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
 * permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */
import { type PropType, computed, defineComponent, onBeforeUnmount, useTemplateRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import ExploreFieldSetting from '../../../trace-explore/components/explore-field-setting/explore-field-setting';
import StatisticsList from '../../../trace-explore/components/statistics-list/statistics-list';
import ExploreConditionMenu from '../../../trace-explore/components/trace-explore-table/components/explore-condition-menu';
import { type IStatisticsFieldItem, useFieldStatisticsPopover } from '../../composables/use-field-statistics-popover';
import { useVisibleTraceLinks } from '../../composables/use-visible-trace-links';
import { type RumEllipsisModeType, RUM_EXPLORE_VIEW_CLASS, RumEllipsisModeEnum, RumModeEnum } from '../../constants';
import { statisticsApi } from '../../services/rum-search';
import { renderRumLoadingCell, RUM_TABLE_SKELETON_ROW_COUNT } from '../rum-explore-skeleton/rum-explore-skeleton';
import { useCellConditionMenu } from './hooks/use-cell-condition-menu';
import { useRumColumns } from './hooks/use-rum-columns';
import { resolveEllipsisTippyOptions } from './utils';
import { useTableScrollOptimize } from '@/hooks/use-table-scroll-optimize';
import CommonTable from '@/pages/alarm-center/components/alarm-table/components/common-table/common-table';
import { usePopover } from '@/pages/alarm-center/components/alarm-table/hooks/use-popover';
import ExploreTableEmpty from '@/pages/trace-explore/components/trace-explore-table/components/explore-table-empty';

import type { TimeRangeType } from '../../../../components/time-range/utils';
import type { BaseTableColumn } from '../../../trace-explore/components/trace-explore-table/typing';
import type {
  FieldAnalysisSelection,
  IRumCommonParams,
  IRumCountDrillDown,
  IRumField,
  IRumSpanRecord,
  IRumTraceInfo,
  RumModeType,
} from '../../typings';
import type { ConditionChangeEvent } from '@/pages/trace-explore/typing';
import type { SlotReturnValue, TdAffixProps } from 'tdesign-vue-next';

import './rum-explore-table.scss';

export default defineComponent({
  name: 'RumExploreTable',
  props: {
    /** 检索视角，决定行标识及字段动作。 */
    mode: {
      type: String as PropType<RumModeType>,
      default: RumModeEnum.SPAN,
    },
    /** 表格数据：当前分页/滚动已加载的 RUM Span 记录 */
    data: {
      type: Array as PropType<IRumSpanRecord[]>,
      default: () => [],
    },
    /** 基础列配置（含列宽覆盖），由上层 useRumColumnConfig 提供 */
    baseColumns: {
      type: Array as PropType<BaseTableColumn[]>,
      required: true,
    },
    /** Span 类型变化时重建底层表格并重新测量列宽。 */
    refreshKey: {
      type: String,
      default: '',
    },
    /** 默认展示列字段名（顺序即列顺序），列设置「恢复默认」的回填来源 */
    defaultFieldKeys: {
      type: Array as PropType<string[]>,
      default: undefined,
    },
    /** 可作为列的字段全集，供字段设置使用 */
    displayableFields: {
      type: Array as PropType<IRumField[]>,
      default: () => [],
    },
    /** 固定显示列字段名：列设置面板中锁定为不可移除，由视角布局预设的固定列透传（数组或 Set） */
    fixedDisplayList: {
      type: [Array, Set] as PropType<Set<string> | string[]>,
      default: () => [],
    },
    /** 是否显示列设置：span 视角选中具体类型（特殊态）时由类型决定列，隐藏设置入口 */
    showSettings: {
      type: Boolean,
      default: true,
    },
    /** 首次加载展示列骨架，同一查询刷新时保留已有行 */
    loading: {
      type: Boolean,
      default: false,
    },
    /** 触底加载中 */
    scrollLoading: {
      type: Boolean,
      default: false,
    },
    /** 是否还有更多数据，控制触底加载 */
    hasMore: {
      type: Boolean,
      default: false,
    },
    /** 滚动容器选择器 */
    scrollContainerSelector: {
      type: String,
      default: `.${RUM_EXPLORE_VIEW_CLASS}`,
    },
    /** 结果集替换或手动刷新时重置 Trace 检索，追加分页时复用当前缓存。 */
    traceLookupKey: {
      type: String,
      default: '',
    },
    /** 表格排序信息,字符串格式，以id为例：倒序 => -id；正序 => id； */
    sort: {
      type: [String, Array] as PropType<string | string[]>,
    },
    /** 统计分析的查询上下文 */
    commonParams: {
      type: Object as PropType<IRumCommonParams>,
      default: () => ({}),
    },
    /** 当前检索的时间范围，用于字段统计分析 */
    timeRange: {
      type: Array as PropType<TimeRangeType>,
      default: () => [],
    },
    /** 当前时区：时间列按 dayjs 全局时区格式化，时区非响应式，需显式传入以驱动时间列重渲染 */
    timezone: {
      type: String,
      default: '',
    },
    /** 字段映射表：按字段名快速查找字段元数据（性能优化方案，非必填） */
    fieldMap: {
      type: Object as PropType<Map<string, IRumField>>,
      default: () => new Map(),
    },
    /** 表格空数据类型 */
    emptyType: {
      type: String as PropType<'empty' | 'search-empty'>,
      default: 'search-empty',
    },
    /** 表头吸顶配置，需注意表格相对于哪个容器滚动 */
    headerAffixedTop: {
      type: [Boolean, Object] as PropType<boolean | TdAffixProps>,
    },
    /** 横向滚动条吸底配置，需注意表格相对于哪个容器滚动 */
    horizontalScrollAffixedBottom: {
      type: [Boolean, Object] as PropType<boolean | TdAffixProps>,
    },
    /** 激活行 key（当前为 events 抽屉打开时的行 span_id）：整行高亮，空串表示无激活行 */
    activeRowKey: {
      type: String,
      default: '',
    },
    /** 激活的 events 列键：与 activeRowKey 成对传入，命中单元格中蓝高亮 */
    activeColKey: {
      type: String,
      default: '',
    },
    /** 单元格文本省略方式，默认 ...yz（开头省略） */
    ellipsisMode: {
      type: String as PropType<RumEllipsisModeType>,
      default: RumEllipsisModeEnum.START,
    },
  },
  emits: {
    /** 点击 events.* 列单元格，回传该行数据与列键，供上层打开 events 数组列表抽屉 */
    eventsCellClick: (_target: { colKey: string; row: IRumSpanRecord }) => true,
    /** 点击单元格筛选值或统计列表触发，回传检索条件 */
    conditionChange: (_condition: ConditionChangeEvent) => true,
    /** 字段设置变更，回传新的展示字段列表 */
    displayFieldChange: (_fields: string[]) => true,
    /** 列宽调整变更，回传各列宽覆盖 { colKey: width } */
    columnResizeChange: (_width: Record<string, number>) => true,
    /** 表格排序变更，回传排序字符串（正序/倒序） */
    sortChange: (sort: string | string[]) => typeof sort === 'string' || Array.isArray(sort),
    /** 表格滚动触底，触发加载更多数据 */
    scrollToEnd: () => true,
    /** 点击清空检索条件 */
    clearFilter: () => true,
    /** 点击 Span 名称 / View 页面 URL，打开该行的详情抽屉 */
    openDetail: (_row: Record<string, unknown>) => true,
    /** 点击 Session，回传来源行与关联会话 ID。 */
    openSessionDetail: (_row: IRumSpanRecord, _sessionId: string) => true,
    /** 点击 Trace，回传全局检索命中的 Trace 及其所属应用。 */
    openTraceDetail: (_trace: IRumTraceInfo) => true,
    /** 点击数量统计列，回传目标视角与跳转后携带的检索条件 */
    countClick: (_target: IRumCountDrillDown) => true,
    /** 高亮行变化回调（透传 CommonTable activeChange）：行点击 / 键盘高亮时回传，高亮状态由上层维护 */
    activeChange: (rowKeys: Array<number | string>) => Array.isArray(rowKeys),
  },
  /**
   * @description 连接列渲染、表格交互和关联 Trace 的可见性检索。
   * @param props 当前表格的数据、列配置和结果集状态
   * @param context Vue 组件上下文，用于把详情和筛选操作传给页面
   * @returns 表格渲染所需的状态、列配置和交互方法
   */
  setup(props, { emit }) {
    const { t } = useI18n();
    /** Span 名称、目标元素 Selector 和复合列操作共用的悬浮层控制器。 */
    const hoverPopoverTools = usePopover();
    /** CommonTable 组件实例 ref，用于滚动时禁用 pointerEvents、单元格事件委托 */
    const tableRef = useTemplateRef<InstanceType<typeof CommonTable>>('tableRef');
    /** 表格根节点，用于确定 Trace 行标记及其滚动容器。 */
    const tableElement = computed(() => tableRef.value?.$el as HTMLElement | undefined);
    /** 当前结果集的 Trace 观察器和命中缓存，由各复合列共享。 */
    const traceLinks = useVisibleTraceLinks({
      active: () => !props.loading,
      scrollRoot: () => tableElement.value?.closest(props.scrollContainerSelector) ?? null,
    });
    /** 单元格检索条件菜单组件实例 ref，其 $el 作为 popover 内容 */
    const conditionMenuRef = useTemplateRef<InstanceType<typeof ExploreConditionMenu>>('conditionMenuRef');
    /** 触底加载前记录的滚动位置，数据追加后还原以避免仍停在底部重复触发 */
    let scrollTopBeforeLoad: null | number = null;
    /** 本地请求锁：从发起加载到滚动位置恢复后的下一帧，阻止重复触底加载。 */
    let isRequestingLock = false;
    /** 复合列成员可以引用没有作为独立列展示的字段。 */
    const fieldMap = computed(() => {
      if (props.fieldMap?.size) {
        return props.fieldMap;
      }
      return new Map(props.displayableFields.map(field => [field.name, field]));
    });

    const { selectField, showPopover, statisticsListRef, destroyPopover, openPopover, updatePopoverPosition } =
      useFieldStatisticsPopover();

    /** 转成共享统计面板所需的字段形状。 */
    const toStatisticsField = (field: IRumField) =>
      ({ ...field, levelAlias: field.alias, levelName: field.name }) as unknown as IStatisticsFieldItem;
    /** 打开分析浮层：初始分析字段置顶，其余候选由 StatisticsList 以字段 Tab 展示。 */
    const openFieldAnalysis = (trigger: Element, selection: FieldAnalysisSelection) => {
      const fields = [selection.field, ...selection.candidates.filter(field => field.name !== selection.field.name)];
      openPopover(trigger, fields.map(toStatisticsField));
    };
    const {
      rowKey: tableRowKey,
      columns,
      tableSort,
      toQuerySort,
    } = useRumColumns(props, () => fieldMap.value, {
      get mode() {
        return props.mode;
      },
      getTraceInfo: traceId => traceLinks.traceInfoMap.value.get(traceId),
      hoverPopoverTools,
      isActive: (rowId, colKey) =>
        !!props.activeRowKey && props.activeRowKey === rowId && props.activeColKey === colKey,
      events: {
        // 复合列的分类排序直接产出请求排序，不再经过 TDesign 的列键转换。
        onColumnSort: (order, field) => emit('sortChange', order ? `${order === 'desc' ? '-' : ''}${field}` : ''),
        onEventsCellClick: (row, colKey) => emit('eventsCellClick', { colKey, row }),
        onOpenDetail: row => emit('openDetail', row),
        onCountClick: payload => emit('countClick', payload),
        onFieldAnalysis: openFieldAnalysis,
        onOpenSessionDetail: (row, sessionId) => emit('openSessionDetail', row, sessionId),
        onOpenTraceDetail: trace => emit('openTraceDetail', trace),
      },
    });

    // 切换结果集先清理旧流，再等表格 DOM 更新后注册当前行。
    watch(() => props.traceLookupKey, traceLinks.reset);
    watch(
      [tableElement, columns, () => props.data, () => props.loading, () => props.traceLookupKey],
      () => traceLinks.observeRows(props.loading ? null : tableElement.value),
      { flush: 'post' }
    );

    /**
     * 单元格检索条件菜单：普通单元格左键点击弹出菜单；CLICK 类型列与数量统计列左键已用于详情 / 下钻，
     * 统一由右键弹出同一个菜单。菜单项行为与 trace 检索完全一致（复制 / 添加到本次检索 / 从本次检索中排除 / 新建检索）。
     */
    const { activeConditionMenuTarget, cacheRows, clearCache, closeMenu, hideMenu, menuAnchor } = useCellConditionMenu({
      delegationRoot: tableRef,
      menuRef: conditionMenuRef,
      rowKey: tableRowKey,
    });

    const memberAnalysisMenu = computed(() => {
      const field = fieldMap.value.get(activeConditionMenuTarget.colId);
      const anchor = menuAnchor.value;
      if (!field?.is_dimensions || !anchor) return [];
      return [
        {
          id: 'field-analysis',
          icon: 'icon-Chart',
          name: t('字段分析'),
          onClick: () => openFieldAnalysis(anchor, { field, candidates: [field] }),
        },
      ];
    });

    /** 当前展示列的字段 key 列表，供字段设置组件使用 */
    const displayFieldKeys = computed(() => props.baseColumns.map(col => col.colKey));

    /**
     * 列设置列：与展示列一起组成传给表格的列配置。
     * 列配置引用必须跨渲染稳定，否则每次数据追加 / 加载态变化都会让表格重建所有列的单元格渲染函数。
     */
    const fieldSettingColumn = computed<BaseTableColumn>(() => {
      // 显式读取列设置相关入参：它们变化时重建列配置，title 闭包与同一份快照保持一致
      const { defaultFieldKeys, displayableFields, fixedDisplayList } = props;
      const targetList = displayFieldKeys.value;
      return {
        colKey: '__col_setting__',
        width: 32,
        minWidth: 32,
        fixed: 'right',
        align: 'center',
        resizable: false,
        thClassName: '__table-custom-setting-col__',
        title: (() =>
          (
            <ExploreFieldSetting
              class='table-field-setting'
              defaultFields={defaultFieldKeys}
              dragHandle='.list-item-left'
              fixedDisplayList={fixedDisplayList}
              popoverTheme='rum-explore-field-setting'
              showFieldName={true}
              sourceList={displayableFields}
              targetList={targetList}
              onConfirm={fields => emit('displayFieldChange', fields)}
            />
          ) as unknown as SlotReturnValue) as BaseTableColumn['title'],
        cellRenderer: () => null,
      };
    });

    /** 表格实际渲染的列：仅在列集合或列设置相关入参变化时重建，滚动加载等状态变化复用同一引用 */
    const finalColumns = computed<BaseTableColumn[]>(() =>
      props.showSettings ? [...columns.value, fieldSettingColumn.value] : columns.value
    );

    /** 骨架单元格渲染保持引用稳定，避免触发 CommonTable 的列配置重算 */
    const renderLoadingCell = (column: BaseTableColumn, rowIndex: number) =>
      renderRumLoadingCell(
        column.colKey,
        rowIndex,
        !!fieldMap.value.get(column.colKey)?.composite
      ) as unknown as SlotReturnValue;

    /** 受控高亮行 keys：行点击 / 键盘高亮与 events / span 详情抽屉共用（activeRowKey）；computed 保持引用稳定，避免重复触发 CommonTable 同步 */
    const activeRowKeys = computed(() => (props.activeRowKey ? [props.activeRowKey] : []));

    /**
     * @description 滚动触底加载更多
     * @param onlyNoScrollBar 为 true 时仅处理无滚动条场景（大屏内容未撑满视口），避免数据追加后仍粘在底部而重复触发
     */
    const handleScrollToEnd = (target?: HTMLElement, onlyNoScrollBar = false) => {
      if (!props.hasMore || !target) {
        return;
      }
      const { scrollHeight, scrollTop, clientHeight } = target;
      const isEnd = !!scrollTop && Math.abs(scrollHeight - scrollTop - clientHeight) < 1;
      const noScrollBar = scrollHeight < clientHeight + 1;
      const shouldRequest = onlyNoScrollBar ? noScrollBar : noScrollBar || isEnd;
      if (!shouldRequest) return;
      if (!(props.loading || props.scrollLoading || isRequestingLock)) {
        // 记录触底前的滚动位置，请求完成后还原
        if (isEnd) {
          scrollTopBeforeLoad = scrollTop;
        }
        // 在父组件更新 scrollLoading 前先锁住触底事件。
        isRequestingLock = true;
        emit('scrollToEnd');
      }
    };

    /** 滚动时关闭统计 popover 与单元格条件菜单（避免 popover 与单元格错位），触底时触发加载更多 */
    useTableScrollOptimize({
      targetElement: tableRef,
      scrollContainerElement: props.scrollContainerSelector,
      onScroll: (event: Event) => {
        destroyPopover();
        hoverPopoverTools.hidePopover();
        hideMenu();
        handleScrollToEnd(event.target as HTMLElement);
      },
    });

    // 分页状态和数据一起处理，避免请求结束时提前解除滚动保护。
    watch(
      [() => props.data, () => props.scrollLoading],
      ([newData, scrollLoading], [oldData], onCleanup) => {
        if (scrollLoading) {
          isRequestingLock = true;
          return;
        }
        if (newData === oldData) {
          // 追加失败时保留滚动位置，供重试成功后恢复。
          isRequestingLock = false;
          return;
        }
        // 新查询（数据变少或从无到有）时清空记录的滚动位置，避免把旧位置恢复到新结果
        if (!oldData?.length || (newData?.length ?? 0) <= oldData.length) {
          scrollTopBeforeLoad = null;
          clearCache();
        }
        // 单元格条件菜单只能从 DOM 上拿到 rowId/colId，这里按行缓存以便回源取值
        cacheRows(newData);
        let frameId = requestAnimationFrame(() => {
          const container = document.querySelector<HTMLElement>(props.scrollContainerSelector);
          const finishScrollUpdate = () => {
            scrollTopBeforeLoad = null;
            isRequestingLock = false;
            // 仅无滚动条时自动补全，兼容屏幕过大或 dpr 很小的场景
            if (container) handleScrollToEnd(container, true);
          };
          if (!container || scrollTopBeforeLoad === null) {
            finishScrollUpdate();
            return;
          }
          const maxScrollTop = container.scrollHeight - container.clientHeight;
          // 预留安全边距，避免还原后仍满足触底条件而循环加载。
          if (maxScrollTop > 0) {
            container.scrollTop = Math.max(1, Math.min(scrollTopBeforeLoad, maxScrollTop - 2));
          }
          // 等恢复位置产生的 scroll 事件处理完再释放锁。
          frameId = requestAnimationFrame(finishScrollUpdate);
        });
        onCleanup(() => cancelAnimationFrame(frameId));
      },
      { immediate: true, flush: 'post' }
    );

    onBeforeUnmount(() => {
      destroyPopover();
    });

    watch(
      () => props.loading,
      loading => {
        if (!loading) return;
        scrollTopBeforeLoad = null;
        hoverPopoverTools.hidePopover();
        hideMenu();
      }
    );

    return {
      t,
      activeConditionMenuTarget,
      activeRowKeys,
      closeMenu,
      columns,
      displayFieldKeys,
      finalColumns,
      memberAnalysisMenu,
      renderLoadingCell,
      selectField,
      showPopover,
      resolvedFieldMap: fieldMap,
      statisticsListRef,
      tableRef,
      tableRowKey,
      tableSort,
      toQuerySort,
      destroyPopover,
      updatePopoverPosition,
    };
  },
  render() {
    const showSkeleton = this.loading && !this.data.length;
    const refreshing = this.loading && !showSkeleton;
    const { headerAffixedTop } = this;
    const refreshOffsetTop = typeof headerAffixedTop === 'object' ? (headerAffixedTop?.offsetTop ?? 0) : 0;
    return (
      <div
        class='rum-explore-table-wrap'
        aria-busy={this.loading || this.scrollLoading}
      >
        {refreshing && (
          <div
            style={{ top: `${refreshOffsetTop}px` }}
            class='rum-table-refresh'
            aria-label={this.t('加载中...')}
            role='status'
          />
        )}
        <div
          class='rum-table-content'
          inert={this.loading ? true : undefined}
        >
          <CommonTable
            ref='tableRef'
            class={['rum-explore-table', { 'is-refreshing': refreshing }]}
            data={
              showSkeleton
                ? Array.from({ length: RUM_TABLE_SKELETON_ROW_COUNT }, (_, index) => ({
                    [this.tableRowKey]: `loading-${index}`,
                  }))
                : this.data
            }
            empty={() =>
              (
                <ExploreTableEmpty
                  showOperation={this.emptyType === 'search-empty'}
                  type={this.emptyType}
                  onClearFilter={() => this.$emit('clearFilter')}
                />
              ) as unknown as SlotReturnValue
            }
            lastFullRow={(): SlotReturnValue =>
              this.data?.length && this.scrollLoading
                ? ((
                    <div
                      class='rum-table-append-skeleton'
                      aria-label={this.t('加载中...')}
                      role='status'
                    >
                      {Array.from({ length: 3 }, (_, rowIndex) => (
                        <div
                          key={rowIndex}
                          class='rum-table-append-row'
                          aria-hidden='true'
                        >
                          {this.columns.map(column => (
                            <div
                              key={column.colKey}
                              style={{ flex: `${Number(column.width) || 120} 0 ${Number(column.width) || 120}px` }}
                              class='rum-table-append-cell'
                            >
                              {renderRumLoadingCell(
                                column.colKey,
                                rowIndex,
                                !!this.resolvedFieldMap.get(column.colKey)?.composite
                              )}
                            </div>
                          ))}
                          {this.showSettings && <div class='rum-table-append-settings' />}
                        </div>
                      ))}
                    </div>
                  ) as unknown as SlotReturnValue)
                : null
            }
            activeRowKeys={this.activeRowKeys}
            activeRowType='single'
            autoFillSpace={!this.data.length && !this.loading}
            columns={this.finalColumns}
            headerAffixedTop={headerAffixedTop}
            horizontalScrollAffixedBottom={this.horizontalScrollAffixedBottom}
            loading={showSkeleton}
            loadingCell={this.renderLoadingCell}
            refreshKey={this.refreshKey}
            resolveEllipsisTippyOptions={resolveEllipsisTippyOptions}
            rowKey={this.tableRowKey}
            sort={this.tableSort}
            onActiveChange={(rowKeys: Array<number | string>) => this.$emit('activeChange', rowKeys)}
            onColumnResizeChange={(ctx: { columnsWidth: Record<string, number> }) =>
              this.$emit('columnResizeChange', ctx.columnsWidth)
            }
            onSortChange={(sort: string | string[]) => this.$emit('sortChange', this.toQuerySort(sort))}
          />
        </div>

        <StatisticsList
          ref='statisticsListRef'
          api={statisticsApi}
          commonParams={this.commonParams as any}
          field={this.selectField}
          isShow={this.showPopover}
          timeRange={this.timeRange as any}
          onConditionChange={(condition: ConditionChangeEvent) => this.$emit('conditionChange', condition)}
          onContentRendered={this.updatePopoverPosition}
          onShowMore={this.destroyPopover}
        />

        <div style='display: none'>
          <ExploreConditionMenu
            ref='conditionMenuRef'
            conditionKey={this.activeConditionMenuTarget.colId}
            conditionValue={this.activeConditionMenuTarget.conditionValue}
            customMenuList={this.memberAnalysisMenu}
            onConditionChange={(condition: ConditionChangeEvent) => this.$emit('conditionChange', condition)}
            onMenuClick={this.closeMenu}
          />
        </div>
      </div>
    );
  },
});

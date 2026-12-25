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
import { computed, defineComponent, onBeforeUnmount, shallowRef, watch } from 'vue';
import type { PropType } from 'vue';

import { Exception } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import RumColumnSort from '../../../components/rum-explore-table/components/column-sort/column-sort';
import { RATING_META, RumTimelineEllipsisEnum, RumTimelineViewTabEnum } from '../../constants';
import { sortTimelineItems } from '../../utils/timeline-transform';
import WaterfallChart from '../detail-sections/waterfall-chart';
import TimelineSpanRow from './timeline-span-row';
import TimelineViewHeader from './timeline-view-header';

import type { IRumTraceInfo, RumSortOrder } from '../../../typings';
import type {
  IRumTimelineSpanVM,
  RumTimelineSortFieldType,
  IRumTimelineViewVM,
  RumTimelineEllipsisType,
  RumTimelineViewTabType,
} from '../../typings';

import './trace-context-panel.scss';

/** 骨架屏占位行数，与默认可见行数接近 */
const SKELETON_ROW_COUNT = 6;

/** 卡片内子 tab 配置：顺序即展示顺序，图标取项目图标库的类名，label 为 i18n key，渲染时统一翻译 */
const TAB_OPTIONS: { icon: string; label: string; name: RumTimelineViewTabType }[] = [
  { name: RumTimelineViewTabEnum.EVENTS, icon: 'icon-mc-list', label: '事件列表' },
  { name: RumTimelineViewTabEnum.WATERFALL, icon: 'icon-shixutu', label: '页面加载时序' },
];

/**
 * 「链路上下文」tab 内容：当前 Span 所属 View 的全部 Span 链路。
 * 只负责加载 / 异常 / 空态与列表编排，数据与展开状态由 useTraceContext 提供。
 * 事件列表排序为受控模式：排序态由数据层持有，与命中定位顺序共用同一份状态。
 */
export default defineComponent({
  name: 'TraceContextPanel',
  props: {
    loading: {
      type: Boolean,
      default: false,
    },
    /** 接口失败 */
    error: {
      type: Boolean,
      default: false,
    },
    view: {
      type: Object as PropType<IRumTimelineViewVM | null>,
      default: null,
    },
    items: {
      type: Array as PropType<IRumTimelineSpanVM[]>,
      default: () => [],
    },
    spanType: {
      type: String,
    },
    /** 整张卡片是否展开：折叠时只保留 View 头部的概览行 */
    expanded: {
      type: Boolean,
      default: true,
    },
    /** 「事件名称」「补充信息」列文本超出的省略位置 */
    ellipsis: {
      type: String as PropType<RumTimelineEllipsisType>,
      default: RumTimelineEllipsisEnum.START,
    },
    /** 是否展示当前定位标识：点击「定位当前」后才展示，默认不显示 */
    locateActive: {
      type: Boolean,
      default: false,
    },
    /** 当前定位到的搜索命中项 span_id：命中行中该行加橙色描边 */
    activeMatchSpanId: {
      type: String,
      default: '',
    },
    /** 事件列表当前排序的列：由数据层持有（受控），空串表示不排序 */
    sortField: {
      type: String as PropType<RumTimelineSortFieldType>,
      default: '',
    },
    /** 事件列表当前排序方向，sortField 为空时无意义 */
    sortOrder: {
      type: String as PropType<RumSortOrder>,
      default: '',
    },
  },
  emits: {
    toggleExpand: () => true,
    fold: (_spanId: string, _kind: 'children' | 'same') => true,
    /** 事件列表排序态变化：把当前列与方向回传数据层，由其统一维护展示顺序与命中定位 */
    sortChange: (_field: RumTimelineSortFieldType, _order: RumSortOrder) => true,
    spanClick: (_span: IRumTimelineSpanVM) => true,
    traceClick: (_trace: IRumTraceInfo) => true,
    viewClick: (_view: IRumTimelineViewVM) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 卡片内子 tab：事件列表 / 页面加载时序，每张卡片各自维护，默认展示事件列表 */
    const activeTab = shallowRef<RumTimelineViewTabType>(RumTimelineViewTabEnum.EVENTS);
    /** 是否有页面加载时序数据：无数据时不展示该 tab */
    const hasWaterfall = computed(() => Boolean(props.view?.waterfall?.rows?.length));
    /** 瀑布图是否带指标时间点（TTFB / FCP / LCP 等）：无时间点时评级图例无可指向对象，不展示 */
    const hasWaterfallMarkers = computed(() => Boolean(props.view?.waterfall?.markers?.length));
    /** 无瀑布图数据时只保留事件列表 tab */
    const tabs = computed(() =>
      hasWaterfall.value ? TAB_OPTIONS : TAB_OPTIONS.filter(tab => tab.name !== RumTimelineViewTabEnum.WATERFALL)
    );

    /**
     * 事件列表最终渲染的行序：不排序时保持接口顺序；
     * 排序时只对顶层行（depth = 0，含折叠展开的同类兄弟行）重排，其下的子事件跟随父行，
     * 保持缩进引导线与吸顶分组的父子连续关系。排序键取自行的原始数值，缺失值统一排到末尾。
     * 行序与数据层 `orderedMatchIds` 共用同一套排序工具，保证翻页定位与视觉顺序一致。
     */
    const displayItems = computed<IRumTimelineSpanVM[]>(() =>
      sortTimelineItems(props.items, props.sortField, props.sortOrder)
    );

    /** 点击排序图标：三态循环 升序 → 降序 → 取消；切换列时回到升序。排序态回传数据层维护 */
    function handleSortChange(field: 'duration' | 'size' | 'time', order: RumSortOrder) {
      emit('sortChange', order ? field : '', order);
    }

    /** 切换 View（卡片复用时）把子 tab 复位，避免沿用上一张卡片的状态；排序态由数据层在维度切换时复位 */
    watch(
      () => props.view?.spanId,
      () => {
        activeTab.value = RumTimelineViewTabEnum.EVENTS;
      }
    );

    /** 瀑布图数据缺失时把选中的瀑布图 tab 回落到事件列表，避免内容为空 */
    watch(hasWaterfall, value => {
      if (!value && activeTab.value === RumTimelineViewTabEnum.WATERFALL) {
        activeTab.value = RumTimelineViewTabEnum.EVENTS;
      }
    });

    /**
     * 卡片被类别筛选卸载（未命中 View 整卡移除）时，若仍处于排序态则复位数据层排序，
     * 避免筛选恢复后卡片重新挂载、表头已回到未排序，但数据层仍按排序态继续取消「连续同类事件」合并。
     */
    onBeforeUnmount(() => {
      if (props.sortField || props.sortOrder) emit('sortChange', '', '');
    });

    function renderTabs() {
      return (
        <div class='trace-context-tabs'>
          {tabs.value.map(tab => (
            <div
              key={tab.name}
              class={{ 'trace-context-tab': true, 'is-active': activeTab.value === tab.name }}
              onClick={() => {
                activeTab.value = tab.name;
              }}
            >
              <i class={['icon-monitor', tab.icon]} />
              <span class='tab-label'>{t(tab.label)}</span>
            </div>
          ))}
          {/* 页面加载时序 tab 右侧的等级标识：选中该 tab 且存在指标时间点时展示 */}
          {activeTab.value === RumTimelineViewTabEnum.WATERFALL && hasWaterfallMarkers.value
            ? renderRatingLegend()
            : null}
        </div>
      );
    }

    /** tab 栏右侧的等级标识：良好 / 需改进 / 差，文案与配色复用评级元数据 */
    function renderRatingLegend() {
      return (
        <div class='trace-context-rating-legend'>
          {Object.entries(RATING_META).map(([key, meta]) => (
            <span
              key={key}
              style={{ '--status-color': meta.color }}
              class='trace-context-rating-legend-item'
            >
              {meta.alias}
            </span>
          ))}
        </div>
      );
    }

    function renderSkeleton() {
      return (
        <div class='trace-context-card'>
          <div class='trace-context-skeleton-header'>
            <div class='skeleton-element skeleton-title' />
            <div class='skeleton-element skeleton-detail' />
          </div>
          <div class='trace-context-timeline'>
            {Array.from({ length: SKELETON_ROW_COUNT }, (_, index) => (
              <div
                // biome-ignore lint/suspicious/noArrayIndexKey: 骨架屏为静态占位行，不增删、不重排。
                key={index}
                class='trace-context-skeleton-row'
              >
                <div class='skeleton-element' />
              </div>
            ))}
          </div>
        </div>
      );
    }

    /** 可排序列头：文字 + 双三角排序图标，点击图标在升序 / 降序 / 取消之间循环 */
    function renderSortableHeader(field: 'duration' | 'size' | 'time', label: string) {
      return (
        <span class='col-sort-header'>
          <span class='col-sort-label'>{label}</span>
          <RumColumnSort
            sort={props.sortField === field ? props.sortOrder : ''}
            onSortChange={order => handleSortChange(field, order)}
          />
        </span>
      );
    }

    /** 事件列表表头列，顺序与行内列一致；「时间」「资源大小」「耗时」支持排序 */
    function renderTableHeader() {
      return (
        <div class='trace-context-table-header'>
          <span class='col-time'>{renderSortableHeader('time', t('时间'))}</span>
          <span class='col-name'>{t('事件名称')}</span>
          <span class='col-fold' />
          <span class='col-supplement'>{t('补充信息')}</span>
          <span class='col-size'>{renderSortableHeader('size', t('资源大小'))}</span>
          <span class='col-duration'>{renderSortableHeader('duration', t('耗时'))}</span>
        </div>
      );
    }

    function renderRow(item: IRumTimelineSpanVM) {
      return (
        <TimelineSpanRow
          key={item.spanId}
          activeMatchSpanId={props.activeMatchSpanId}
          data={item}
          ellipsis={props.ellipsis}
          locateActive={props.locateActive}
          onFold={(spanId, kind) => emit('fold', spanId, kind)}
          onSpanClick={span => emit('spanClick', span)}
          onTraceClick={trace => emit('traceClick', trace)}
        />
      );
    }

    function renderItems() {
      const items = displayItems.value;
      if (!items.length) {
        return (
          <Exception
            class='trace-context-empty'
            description={t('暂无数据')}
            scene='part'
            type='empty'
          />
        );
      }
      /**
       * 展开子事件的第一级父行（groupSize > 1）与其展开的后代行包进同一分组容器，
       * 父行在容器内吸顶：滚到该组之上时父行固定在事件表头下方，滚出该组后自然离开。
       */
      const rows: JSX.Element[] = [];
      let index = 0;
      while (index < items.length) {
        const item = items[index];
        const groupSize = item.groupSize ?? 1;
        if (groupSize > 1) {
          const group = items.slice(index, index + groupSize);
          rows.push(
            <div
              key={item.spanId}
              class='timeline-span-group'
            >
              {group.map(renderRow)}
            </div>
          );
          index += groupSize;
        } else {
          rows.push(renderRow(item));
          index += 1;
        }
      }
      return rows;
    }

    function renderContent() {
      if (props.loading) return renderSkeleton();
      if (props.error) {
        return (
          <Exception
            class='trace-context-empty'
            description={t('查询链路上下文失败，请稍后重试')}
            scene='part'
            type='500'
          />
        );
      }
      if (!props.view) {
        return (
          <Exception
            class='trace-context-empty'
            description={t('暂无链路上下文数据')}
            scene='part'
            type='empty'
          />
        );
      }
      return (
        <div class={['trace-context-card', { 'is-expanded': props.expanded }]}>
          <TimelineViewHeader
            data={props.view}
            ellipsis={props.ellipsis}
            expanded={props.expanded}
            spanType={props.spanType}
            onToggle={() => emit('toggleExpand')}
            onViewClick={view => emit('viewClick', view)}
          />
          {props.expanded ? (
            <>
              {renderTabs()}
              {activeTab.value === RumTimelineViewTabEnum.WATERFALL ? (
                props.view.waterfall ? (
                  <WaterfallChart
                    data={props.view.waterfall}
                    showTitle={false}
                  />
                ) : null
              ) : (
                <div class='trace-context-timeline'>
                  {renderTableHeader()}
                  {renderItems()}
                </div>
              )}
            </>
          ) : null}
        </div>
      );
    }

    return () => (
      <div
        class='rum-trace-context'
        data-span-id={props.view?.spanId}
      >
        {renderContent()}
      </div>
    );
  },
});

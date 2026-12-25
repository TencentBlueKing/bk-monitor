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
import { computed, defineComponent, nextTick, onBeforeUnmount, shallowRef, useTemplateRef, watch } from 'vue';
import type { PropType } from 'vue';

import { Exception } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { RumTimelineEllipsisEnum, RumTimelineSortEnum } from '../../constants';
import TraceContextPanel from './trace-context-panel';

import type { IRumTraceInfo, RumSortOrder } from '../../../typings';
import type {
  IRumTimelineCardVM,
  IRumTimelineSpanVM,
  RumTimelineSortFieldType,
  IRumTimelineViewVM,
  RumTimelineEllipsisType,
  RumTimelineSortType,
} from '../../typings';

import './timeline-view-list.scss';

/**
 * 时间轴列表：首尾分隔条 + View 卡片纵向排列。
 * 会话时间轴与会话内 View 的链路上下文共用，差异只在传入的卡片与文案。
 */
export default defineComponent({
  name: 'TimelineViewList',
  props: {
    /** 排序后的 View 卡片列表 */
    cards: {
      type: Array as PropType<IRumTimelineCardVM[]>,
      default: () => [],
    },
    loading: {
      type: Boolean,
      default: false,
    },
    /** 接口失败 */
    error: {
      type: Boolean,
      default: false,
    },
    /** 筛选生效时卡片默认展开，保证命中项可见 */
    hasFilter: {
      type: Boolean,
      default: false,
    },
    /** 当前详情的 span 类型，透传给卡片头部判断是否展示「View 详情」 */
    spanType: {
      type: String,
    },
    /** 排序方向：只影响首尾分隔条的位置，排序由数据层完成 */
    sort: {
      type: String as PropType<RumTimelineSortType>,
      default: RumTimelineSortEnum.ASC,
    },
    /** 开始日期，为空时不展示开始分隔条 */
    beginText: {
      type: String,
      default: '',
    },
    /** 总时长文本，为空时不展示结束分隔条 */
    endText: {
      type: String,
      default: '',
    },
    /** 「事件名称」「补充信息」列文本超出的省略位置 */
    ellipsis: {
      type: String as PropType<RumTimelineEllipsisType>,
      default: RumTimelineEllipsisEnum.START,
    },
    /** 「定位当前」触发信号：递增时强制展开包含当前行 / 当前 View 的卡片 */
    locateSignal: {
      type: Number,
      default: 0,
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
    /** 顶部吸顶的筛选栏节点：测量其高度，让 View 头部等吸顶元素顺延到它下方 */
    filterBarRef: {
      type: Object as PropType<HTMLElement | null>,
      default: null,
    },
  },
  emits: {
    fold: (_spanId: string, _kind: 'children' | 'same') => true,
    /** 事件列表排序态变化：把卡片 key 与当前列 / 方向回传数据层，由其统一维护展示顺序与命中定位 */
    sortChange: (_cardKey: string, _field: RumTimelineSortFieldType, _order: RumSortOrder) => true,
    spanClick: (_span: IRumTimelineSpanVM) => true,
    traceClick: (_trace: IRumTraceInfo) => true,
    viewClick: (_view: IRumTimelineViewVM) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 手风琴展开的 View：一次只展开一张卡片，空串表示全部折叠 */
    const expandedKey = shallowRef('');
    const pendingMatchSpanId = shallowRef('');

    /** 当前 View 卡片的标识集合：只比对集合、不比对顺序，切换升序 / 降序时保持已展开的卡片 */
    const viewKeySet = computed(() =>
      props.cards
        .map(card => card.key)
        .sort()
        .join('|')
    );

    /**
     * View 集变化时重选默认展开项：优先当前详情所在 View（会话时间轴下为包含当前 Span 的卡片），
     * 其次首张卡片，保证至少有一张卡片可见内容且当前行在 DOM 中；切换升序 / 降序只改变卡片顺序、
     * 集合不变，此时保留用户已展开的卡片；仅关联 Trace 等卡片内数据变化时也不重置，
     * 避免覆盖用户手动的展开 / 折叠。
     */
    watch(
      viewKeySet,
      () => {
        const cards = props.cards;
        if (!cards.length) {
          expandedKey.value = '';
          return;
        }
        const current = cards.find(card => card.view.isCurrent || card.items.some(item => item.isCurrent));
        expandedKey.value = (current ?? cards[0]).key;
      },
      { immediate: true }
    );

    /** 时间轴列表根节点，用于按标识查询卡片顶部位置以补偿滚动 */
    const listRef = useTemplateRef<HTMLElement>('listRef');

    /**
     * 顶部吸顶的筛选栏高度（含上内边距），注入为 --timeline-sticky-top，
     * 让 View 头部、子 tab、事件表头与吸顶父行依次顺延到筛选栏下缘。
     * 以布局高度 offsetHeight 计，其负 top 偏移不参与。
     */
    const stickyTop = shallowRef(0);
    let filterBarObserver: ResizeObserver | null = null;
    const syncFilterBarHeight = (bar: HTMLElement | null) => {
      filterBarObserver?.disconnect();
      filterBarObserver = null;
      if (!bar) {
        stickyTop.value = 0;
        return;
      }
      stickyTop.value = bar.offsetHeight;
      filterBarObserver = new ResizeObserver(() => {
        stickyTop.value = bar.offsetHeight;
      });
      filterBarObserver.observe(bar);
    };
    watch(
      () => props.filterBarRef,
      bar => syncFilterBarHeight(bar),
      { flush: 'post' }
    );
    onBeforeUnmount(() => {
      filterBarObserver?.disconnect();
      filterBarObserver = null;
    });

    /** 向上查找最近的可滚动祖先（抽屉内容区），用于补偿滚动位置 */
    function getScrollParent(el: HTMLElement | null): HTMLElement | null {
      let node = el?.parentElement ?? null;
      while (node) {
        const { overflowY } = getComputedStyle(node);
        if (overflowY === 'auto' || overflowY === 'scroll') return node;
        node = node.parentElement;
      }
      return null;
    }

    /** 按 View 标识取卡片根节点作为补偿锚点：其顶部与卡片头部对齐，且不参与粘性定位 */
    function findCard(key: string) {
      if (!key || !listRef.value) return null;
      return listRef.value.querySelector<HTMLElement>(`.rum-trace-context[data-span-id="${CSS.escape(key)}"]`);
    }

    /**
     * 点击卡片头部：展开该卡片并收起其它卡片，再次点击同一张则整体折叠。
     * 手风琴切换会让被收起卡片的事件内容消失，其下方卡片的文档位置随之整体上移，
     * 但滚动容器 scrollTop 不变，点击的卡片头部会因此向上漂移。
     * 头部处于吸顶态时卡片根节点自身不动，只有头部会从吸附线弹回卡片布局顶，
     * 因此锚点取头部的视口位置：切换前记录头部位置，DOM 更新后按卡片根的新布局顶补偿 scrollTop，
     * 让头部停留在点击时的位置。
     */
    const handleToggle = async (key: string) => {
      const nextKey = expandedKey.value === key ? '' : key;
      const card = findCard(key);
      const container = getScrollParent(card);
      const header = card?.querySelector<HTMLElement>('.timeline-view-header') ?? null;
      const prevTop = header && container ? header.getBoundingClientRect().top : null;
      expandedKey.value = nextKey;
      if (prevTop === null || !card || !container) return;
      await nextTick();
      const offset = card.getBoundingClientRect().top - prevTop;
      if (offset) container.scrollTop += offset;
    };

    /** 定位当前：找到包含当前行 / 当前 View 的卡片并展开，随后由上层滚动到目标 */
    const expandCurrentCard = () => {
      const current = props.cards.find(card => card.view.isCurrent || card.items.some(item => item.isCurrent));
      if (current) expandedKey.value = current.key;
    };

    watch(
      () => props.locateSignal,
      () => expandCurrentCard()
    );

    /**
     * 搜索命中项翻页时展开包含该命中行的卡片，保证命中行在 DOM 中可见。
     * 命中行可能仍收在同卡片的折叠组内，此时 `card.items` 尚未物化该行，
     * 先用待定位标记挂起，等数据层铺开折叠组后 `cards` 更新再重试；
     * 一旦命中行进入 `items` 就清掉标记，避免关联 Trace 回填、切换排序或其它卡片
     * 折叠刷新 `cards` 时把手风琴抢回命中卡片。
     */
    const expandMatchCard = () => {
      const spanId = pendingMatchSpanId.value;
      if (!spanId) return;
      const target = props.cards.find(card => card.items.some(item => item.spanId === spanId));
      if (!target) return;
      expandedKey.value = target.key;
      pendingMatchSpanId.value = '';
    };
    watch(
      () => props.activeMatchSpanId,
      spanId => {
        pendingMatchSpanId.value = spanId ?? '';
        expandMatchCard();
      }
    );
    watch(
      () => props.cards,
      () => expandMatchCard()
    );

    function renderEmpty() {
      if (props.loading) {
        return (
          <TraceContextPanel
            error={false}
            ellipsis={props.ellipsis}
            items={[]}
            spanType={props.spanType}
            view={null}
            loading
          />
        );
      }
      if (props.error) {
        return (
          <Exception
            class='detail-empty'
            description={t('查询链路上下文失败，请稍后重试')}
            scene='part'
            type='500'
          />
        );
      }
      return (
        <Exception
          class='detail-empty'
          description={props.hasFilter ? t('无匹配的 Span') : t('暂无时间轴数据')}
          scene='part'
          type='empty'
        />
      );
    }

    /** 首尾分隔条：两侧线段夹居中文本，开始条展示开始日期、结束条展示总时长（时长加粗） */
    function renderDivider(type: 'begin' | 'end') {
      const isBegin = type === 'begin';
      return (
        <div class='timeline-range-divider'>
          <div class='divider-line' />
          <div class='divider-text'>
            <i18n-t
              keypath={isBegin ? '{0} 会话开始日' : '会话结束 · 总时长 {0}'}
              tag='span'
            >
              {isBegin ? <span>{props.beginText}</span> : <span class='divider-strong'>{props.endText}</span>}
            </i18n-t>
          </div>
          <div class='divider-line' />
        </div>
      );
    }

    return () => {
      if (!props.cards.length) return renderEmpty();
      /** 倒序时时间由晚到早，结束分隔条随之上移到头部、开始分隔条落到尾部 */
      const isAsc = props.sort === RumTimelineSortEnum.ASC;
      const beginDivider = props.beginText ? renderDivider('begin') : null;
      const endDivider = props.endText ? renderDivider('end') : null;
      /**
       * 吸顶顺延量以 --timeline-sticky-top 注入列表容器，供 View 头部、子 tab、事件表头与吸顶父行依次叠加
       */
      return (
        <div
          ref='listRef'
          class='rum-timeline'
          style={{ '--timeline-sticky-top': `${stickyTop.value}px` }}
        >
          {isAsc ? beginDivider : endDivider}
          {props.cards.map(card => (
            <TraceContextPanel
              key={card.key}
              activeMatchSpanId={props.activeMatchSpanId}
              ellipsis={props.ellipsis}
              error={props.error}
              expanded={expandedKey.value === card.key}
              items={card.items}
              loading={props.loading}
              locateActive={props.locateActive}
              sortField={card.sortField}
              sortOrder={card.sortOrder}
              spanType={props.spanType}
              view={card.view}
              onFold={(spanId, kind) => emit('fold', spanId, kind)}
              onSortChange={(field, order) => emit('sortChange', card.key, field, order)}
              onSpanClick={span => emit('spanClick', span)}
              onToggleExpand={() => handleToggle(card.key)}
              onTraceClick={trace => emit('traceClick', trace)}
              onViewClick={view => emit('viewClick', view)}
            />
          ))}
          {isAsc ? endDivider : beginDivider}
        </div>
      );
    };
  },
});

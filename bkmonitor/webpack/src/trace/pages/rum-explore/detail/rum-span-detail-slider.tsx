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
import {
  computed,
  defineAsyncComponent,
  defineComponent,
  getCurrentInstance,
  nextTick,
  shallowRef,
  toRef,
  watch,
} from 'vue';
import type { FunctionalComponent, PropType } from 'vue';

import { Alert, Button, Exception, Sideslider, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import VueJsonPretty from 'vue-json-pretty';

import { RUM_RECORD_ID_FIELD_MAP, RumModeEnum } from '../constants';
import DetailHeader from './components/detail-header/detail-header';
import DetailSections from './components/detail-sections/detail-sections';
import DetailSkeleton from './components/detail-skeleton/detail-skeleton';
import OriginDataPanel from './components/origin-data-panel/origin-data-panel';
import TimelineFilterBar from './components/trace-context/timeline-filter-bar';
import TimelineViewList from './components/trace-context/timeline-view-list';
import {
  useDetailFormatter,
  useDetailOverview,
  useDetailSections,
  useOriginData,
  useSpanDetail,
  useTraceContext,
} from './composables';
import { RumDetailTabEnum, RumTimelineFilterCategoryEnum } from './constants';
import SliderHeader from '@/components/slider-header/slider-header';
import TemporaryShareNew from '@/components/temporary-share/temporary-share-new';

import type { IRumField, IRumTimeRange, IRumTraceInfo, RumModeType } from '../typings';
import type { IRumDetailContext, IRumTimelineSpanVM, IRumTimelineViewVM, RumDetailTabType } from './typings';

import './rum-span-detail-slider.scss';

const TraceSlider = defineAsyncComponent(
  () => import(/* webpackChunkName: "trace-slider" */ '@/components/trace-slider/trace-slider')
);

/**
 * 详情抽屉（Span / View / Session 共用同一个 Sideslider 入口）。
 *
 * 只负责壳层（标题栏、Tab、加载与空态）与各区块的编排，
 * 「不同 span 类型展示什么」由 detail/registry 的注册表决定；
 * Session 层级无关联数据与关联 Trace，第二个 Tab 换成会话时间轴（按 session_id 取全部 View 卡片），
 * 因此详情类型变化时只切换内容，抽屉本身不重建，避免上一条 / 下一条跨类型切换时闪烁。
 *
 * 链路上下文里点击其他 Span 时，在上层叠一个同组件的嵌套抽屉（最多一层），本抽屉内容保持不变。
 */
export default defineComponent({
  name: 'RumSpanDetailSlider',
  props: {
    isShow: {
      type: Boolean,
      default: false,
    },
    /** 是否为链路上下文打开的嵌套抽屉：不提供上一个 / 下一个与分享，也不再继续嵌套 */
    nested: {
      type: Boolean,
      default: false,
    },
    /** 详情上下文，关闭时传 null */
    context: {
      type: Object as PropType<IRumDetailContext | null>,
      default: null,
    },
    /** 视图配置里的全量字段，用于取字段别名、单位与枚举 */
    fields: {
      type: Array as PropType<IRumField[]>,
      default: () => [],
    },
    /** 当前视角的可检索字段名：详情头部据此判断字段能否点击添加为检索条件 */
    retrievalFieldNames: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    mode: {
      type: String as PropType<RumModeType>,
      required: true,
    },
    /** 详情记录能否按结果列表切换上一条或下一条。 */
    showRecordNavigation: {
      type: Boolean,
      default: true,
    },
    /** 是否展示右下角「定位当前」悬浮按钮：从 Session 列表页进入不显示，从其他层级跳转进入才显示。 */
    showLocate: {
      type: Boolean,
      default: false,
    },
    /** 进入会话详情时来源行在时间轴树里的 span_id，作为「定位当前」的高亮对象。 */
    sourceSpanId: {
      type: String,
      default: '',
    },
  },
  emits: {
    'update:isShow': (_value: boolean) => true,
    /** 详情内点击「添加为检索条件」，回传给列表页 */
    conditionAdd: (_key: string, _value: string) => true,
    previous: () => true,
    next: () => true,
    /** 嵌套抽屉里再点击其他 Span 时，请求上层替换嵌套抽屉的内容 */
    spanOpen: (_context: IRumDetailContext) => true,
  },
  /**
   * @description 组织 RUM 详情、时间轴和嵌套抽屉的状态。
   * @param props 当前详情的来源、上下文和导航设置
   * @param context Vue 组件上下文，用于回传详情操作
   * @returns RUM 详情抽屉的渲染函数
   */
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 列表侧切换上一个 / 下一个时保留当前 tab */
    const activeTab = shallowRef<RumDetailTabType>(RumDetailTabEnum.BASIC);
    const isFullscreen = shallowRef(false);
    /** 顶部「原始数据」开关：开启后常规详情区整体切换为原始 JSON 视图 */
    const showOriginData = shallowRef(false);
    /** Error「堆栈信息：点击定位」信号：递增后由原始数据面板展开 Events 块并滚动过去 */
    const errorStackLocateSignal = shallowRef(0);
    /** 链路上下文的滚动容器：作为行可见性观察的 root */
    const traceContextScrollRef = shallowRef<HTMLElement | null>(null);
    /** 顶部吸顶的筛选栏节点：交由 TimelineViewList 测量高度，让 View 头部等吸顶元素顺延 */
    const timelineFilterBarRef = shallowRef<HTMLElement | null>(null);
    /** 定位当前：展开包含当前行的卡片并滚动到该行，scrollIntoView 命中最近的滚动祖先（本抽屉内容区） */
    const locateSignal = shallowRef(0);
    /** 当前定位标识（蓝色左缘竖线与「当前」旗标）是否已展示：默认不显示，点击「定位当前」后才显示 */
    const locateActive = shallowRef(false);
    const childContext = shallowRef<IRumDetailContext | null>(null);
    const childShow = shallowRef(false);

    /** 关联 Trace 不再新开窗口，直接在本抽屉之上叠一层 Trace 详情侧栏 */
    const traceSliderShow = shallowRef(false);
    const activeTraceInfo = shallowRef<IRumTraceInfo | null>(null);

    const spanType = computed(() => props.context?.span_type || '');
    /** Error 影响面统计沿用页面所选时间范围，详情上下文里已带上 */
    const timeRange = computed<IRumTimeRange>(() => ({
      start_time: props.context?.start_time ?? 0,
      end_time: props.context?.end_time ?? 0,
    }));

    /**
     * 详情视角：嵌套抽屉默认展示链路上下文里的单个 Span（record_id 为 span_id），
     * 顶部 Session / View 入口跳转时由上下文显式指定层级，避免按 Span 语义取数。
     */
    const detailMode = computed<RumModeType>(() =>
      props.nested ? (props.context?.mode ?? RumModeEnum.SPAN) : props.mode
    );
    /** 是否为会话层级详情：会话的第二个 Tab 是时间轴，基础信息不渲染 span 区块 */
    const isSession = computed(() => detailMode.value === RumModeEnum.SESSION);
    /** 会话时间轴的取数维度 */
    const sessionId = computed(() => props.context?.record_id || '');
    const originData = computed(() => detail.value?.origin_data || {});
    const isXhrOrFetch = computed(() => {
      const spanType = detail.value?.overview.items.find(item => item.field_name === 'display.span_type')?.value;
      return ['Resource(fetch)', 'Resource(xhr)'].includes(spanType as string);
    });

    /** 标题栏展示的记录 ID：优先取上层传入的实际 record_id，接口回传值兜底 */
    const recordId = computed(() => props.context?.record_id || detail.value?.span_id || '');
    /** 链路上下文定位用的 Span ID：以接口回传值为准，记录 ID 兜底（View 视角下两者不同） */
    const spanId = computed(() => detail.value?.span_id || props.context?.record_id || '');

    /** 标题文案随检索视角变化 */
    const detailTitle = computed(() => {
      const titleMap = {
        [RumModeEnum.SESSION]: t('Session 详情'),
        [RumModeEnum.VIEW]: t('View 详情'),
        [RumModeEnum.SPAN]: t('Span 详情'),
      };
      return titleMap[detailMode.value] || t('Span 详情');
    });

    /** 标题栏的 ID 标签：按实际渲染视角（嵌套抽屉固定 Span）展示对应的字段名，会话沿用简短的 session_id */
    const recordIdLabel = computed(() => {
      const fieldName = RUM_RECORD_ID_FIELD_MAP[detailMode.value];
      const fallback = detailMode.value === RumModeEnum.SESSION ? 'session_id' : fieldName || 'span_id';
      return getField(fieldName)?.alias || fallback;
    });

    /** 当前 Span 所属的 View，链路上下文按它查询 */
    const viewId = computed(() => {
      const fromOrigin = originData.value.attributes?.['view.id'];
      const fromOverview = detail.value?.overview?.items?.find(item => item.field_name === 'attributes.view.id')?.value;
      return String(fromOrigin ?? fromOverview ?? '');
    });

    /** 当前记录所属的 Session，标题栏跳转会话详情用（与会话时间轴的取数维度区分开） */
    const ownerSessionId = computed(() => {
      const fromOrigin = originData.value.attributes?.['session.id'];
      const fromOverview = detail.value?.overview?.items?.find(
        item => item.field_name === 'attributes.session.id'
      )?.value;
      return String(fromOrigin ?? fromOverview ?? '');
    });

    /** 标题栏的会话 / 页面跳转入口：打开所在层级的详情抽屉；与当前记录相同时不重复展示 */
    const jumpLinks = computed(() =>
      (
        [
          { id: RumModeEnum.SESSION, label: 'Session', value: ownerSessionId.value },
          { id: RumModeEnum.VIEW, label: 'View', value: viewId.value },
        ] as Array<{ id: RumModeType; label: string; value: string }>
      ).filter(link => !!link.value && link.value !== recordId.value)
    );
    const bizId = computed(() => originData.value.bk_biz_id ?? window.cc_biz_id);
    /** 第二个 Tab 的数据源：会话层级用会话时间轴，其余用链路上下文 */
    const timeline = computed(() => (isSession.value ? sessionTimeline : traceContext));

    /** 定位当前的高亮对象：会话时间轴取来源行 span_id，链路上下文取当前详情 Span */
    const locateSpanId = computed(() => (isSession.value ? props.sourceSpanId : spanId.value));
    /** 是否展示「定位当前」悬浮按钮：时间轴有内容、当前 Span 在事件列表中、从关联 Session 进入或链路上下文内展示当前 Span 时才展示 */
    const canLocateCurrent = computed(
      () =>
        props.isShow &&
        activeTab.value === RumDetailTabEnum.TRACE_CONTEXT &&
        !!locateSpanId.value &&
        timeline.value.cards.value.length > 0 &&
        timeline.value.hasCurrentSpan.value &&
        (isSession.value ? props.showLocate : true)
    );

    const { detail, related, loading, relatedLoading, traceInfo } = useSpanDetail({
      context: toRef(props, 'context'),
      mode: detailMode,
      timeRange,
    });

    const { getField, formatField, copyText, resolveCtx } = useDetailFormatter(toRef(props, 'fields'), originData);
    const { headerVM } = useDetailOverview(
      detail,
      spanType,
      formatField,
      getField,
      toRef(props, 'retrievalFieldNames')
    );
    const { sectionVMs } = useDetailSections(detail, spanType, related, resolveCtx, relatedLoading, {
      /** 跳到链路上下文并套用来源卡片对应的快捷筛选类别，清空搜索条件避免与类别叠加后筛空 */
      switchTraceContext: category => {
        activeTab.value = RumDetailTabEnum.TRACE_CONTEXT;
        traceContext.filterCategory.value = category;
        traceContext.updateSearchValues([]);
      },
      /** View「访问概况」计数卡（请求 / 错误 / 动作）：切到链路上下文，按卡片口径写入搜索框并高亮定位（不再走类别裁行） */
      locateCategory: category => {
        activeTab.value = RumDetailTabEnum.TRACE_CONTEXT;
        /** 清空类别筛查避免与搜索条件互相收紧，统一以关键字高亮定位 */
        traceContext.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        traceContext.locateByCategory(category);
      },
      /** WebSocket「查看连接记录」：切到链路上下文 Tab，按连接 ID + Websocket 类型写入搜索条件并定位首个命中 */
      locateConnectionRecords: connectionId => {
        activeTab.value = RumDetailTabEnum.TRACE_CONTEXT;
        /** 清空类别筛查避免与连接 ID 结果互相收紧 */
        traceContext.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        traceContext.locateByConnectionId(connectionId);
      },
      /** Long Task「关联操作：点击查看详情」：切到链路上下文 Tab，写入 Action ID 搜索条件并定位首个命中 */
      locateRelatedAction: actionIds => {
        activeTab.value = RumDetailTabEnum.TRACE_CONTEXT;
        /** 清空类别筛查避免与 Action ID 结果互相收紧 */
        traceContext.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        traceContext.locateByActionIds(actionIds);
      },
      /** Action「关联计数」卡片：切到链路上下文 Tab，按 Action ID + Span 类型写入搜索条件并定位首个命中 */
      locateRelatedCount: (spanType, actionId) => {
        activeTab.value = RumDetailTabEnum.TRACE_CONTEXT;
        traceContext.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        traceContext.locateByActionSpanType(spanType, actionId);
      },
      /** Error「堆栈信息：点击定位」：递增信号，交由原始数据面板展开 Events 块并滚动过去 */
      locateErrorStack: () => {
        errorStackLocateSignal.value += 1;
      },
    });
    const { blocks, keywords } = useOriginData(originData, toRef(props, 'fields'), detailMode);

    const setTraceContextScrollRef = (el: unknown) => {
      traceContextScrollRef.value = (el as HTMLElement) ?? null;
    };

    /** 会话时间轴：按 session_id 取整个会话的 View 卡片（会话层级没有当前 Span，定位对象取来源行 span_id） */
    const sessionTimeline = useTraceContext({
      active: computed(() => props.isShow && isSession.value && activeTab.value === RumDetailTabEnum.TRACE_CONTEXT),
      appName: computed(() => props.context?.app_name || ''),
      bizId,
      currentSpanId: computed(() => props.sourceSpanId),
      dimension: sessionId,
      formatField,
      scope: 'session',
      scrollRoot: traceContextScrollRef,
    });

    /** 链路上下文：按当前 Span 所属 View 取链路，仅非会话层级使用 */
    const traceContext = useTraceContext({
      active: computed(() => props.isShow && !isSession.value && activeTab.value === RumDetailTabEnum.TRACE_CONTEXT),
      appName: computed(() => props.context?.app_name || ''),
      bizId,
      currentSpanId: spanId,
      dimension: viewId,
      formatField,
      scope: 'view',
      scrollRoot: traceContextScrollRef,
    });

    const handleLocateCurrent = () => {
      if (!locateSpanId.value) return;
      locateActive.value = true;
      /** 先铺开当前 Span 所在的折叠组（默认收起，可能被合并进同类折叠或收进 Action 子事件） */
      timeline.value.expandCurrentFolds();
      /** 再扩展开关（可能被用户手动收起），切换后卡片内行才会渲染出来 */
      locateSignal.value += 1;
      nextTick(() => {
        const container = traceContextScrollRef.value;
        if (!container) return;
        const row = container.querySelector<HTMLElement>(`[data-span-id="${locateSpanId.value}"]`);
        row?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      });
    };

    /**
     * 「定位当前」按钮出现即自动定位：目标 Span 进入时间轴、按钮由隐藏切为显示时无需手动点击，
     * 直接复用按钮的定位逻辑滚动到该行；只在按钮出现的那一次触发，避免重复滚动。
     */
    watch(
      canLocateCurrent,
      visible => {
        /**
         * 已有搜索条件、已定位到命中项，或套用了类别筛选（View 计数卡 / Long Task「关联交互」跳转）时跳过：
         * 前者由命中行定位接管，避免与目标命中行的滚动互相竞争；
         * 后者由类别筛选自行铺开全部可见折叠组，自动定位的 expandCurrentFolds 会把它覆盖收起。
         */
        if (
          visible &&
          !timeline.value.activeMatchSpanId.value &&
          !timeline.value.searchValues.value.length &&
          timeline.value.filterCategory.value === RumTimelineFilterCategoryEnum.ALL
        ) {
          handleLocateCurrent();
        }
      },
      { flush: 'post' }
    );

    /**
     * 命中行顶部吸顶的 View 头部 / 子 tab / 事件表头会遮挡滚动区上缘，
     * 可见判定必须排除这段高度，否则被吸顶条盖住的行会被误判为已可见而不滚动。
     * 吸顶条被顶住时其视口 top 高于自身容器的自然位置，据此取真实遮挡下缘。
     */
    function getTimelineVisibleTop(container: HTMLElement, containerRect: DOMRect) {
      let visibleTop = containerRect.top;
      const stickies = Array.from(
        container.querySelectorAll<HTMLElement>(
          '.timeline-filter-bar, .timeline-view-header, .trace-context-tabs, .trace-context-table-header'
        )
      );
      for (const sticky of stickies) {
        const parentRect = sticky.parentElement?.getBoundingClientRect();
        const rect = sticky.getBoundingClientRect();
        const isStuck = !!parentRect && rect.top > parentRect.top + 1;
        if (isStuck && rect.bottom > visibleTop) visibleTop = rect.bottom;
      }
      return visibleTop;
    }

    /** 命中行是否已完整落在「吸顶条下缘 ~ 容器底」这段真正可见的区域内 */
    function isMatchRowVisible(container: HTMLElement, row: HTMLElement) {
      const containerRect = container.getBoundingClientRect();
      const rowRect = row.getBoundingClientRect();
      return rowRect.top >= getTimelineVisibleTop(container, containerRect) && rowRect.bottom <= containerRect.bottom;
    }

    /**
     * 命中行居中到真正可见区域的 scrollTop。
     * 不能直接用 scrollIntoView(block: 'center')：它以整个滚动区为基准，行仍可能被吸顶条遮住。
     */
    function computeMatchScrollTop(container: HTMLElement, row: HTMLElement) {
      const containerRect = container.getBoundingClientRect();
      const rowRect = row.getBoundingClientRect();
      const topInset = Math.max(0, getTimelineVisibleTop(container, containerRect) - containerRect.top);
      const visibleHeight = containerRect.bottom - containerRect.top;
      const rowTopInContent = rowRect.top - containerRect.top + container.scrollTop;
      const target = rowTopInContent + rowRect.height / 2 - (topInset + visibleHeight) / 2;
      const maxScrollTop = container.scrollHeight - container.clientHeight;
      return Math.max(0, Math.min(target, maxScrollTop));
    }

    /** 从元素向上找最近的可滚动祖先：命中行的实际滚动容器即抽屉内容区 */
    function resolveTimelineScroller(el: HTMLElement | null): HTMLElement | null {
      let node = el?.parentElement ?? null;
      while (node) {
        const { overflowY } = getComputedStyle(node);
        if (overflowY === 'auto' || overflowY === 'scroll') return node;
        node = node.parentElement;
      }
      return null;
    }

    /** 命中行翻页 / 「关联操作」跳转后的滚动定位：命中行由橙色描边标识 */
    const scrollToActiveMatch = () => {
      const spanId = timeline.value.activeMatchSpanId.value;
      if (!spanId) return;
      const selector = `.timeline-span-row[data-span-id="${CSS.escape(spanId)}"]`;
      /**
       * 命中行所在卡片由 TimelineViewList 展开、所在折叠组由 useTraceContext 铺开，
       * 行可能晚几帧才挂载，因此按帧重试等待行出现。
       */
      const MAX_RETRY = 20;
      let retry = 0;
      const scroll = () => {
        const root = traceContextScrollRef.value;
        if (!root) return;
        const row = root.querySelector<HTMLElement>(selector);
        if (!row) {
          retry += 1;
          if (retry <= MAX_RETRY) requestAnimationFrame(scroll);
          return;
        }
        /** 滚动容器以命中行实际所处的可滚动祖先为准，避免 scrollTop 落在不滚动的元素上 */
        const container = resolveTimelineScroller(row) ?? root;
        /** 已完整可见则不再滚动，避免命中切换时产生无意义的抖动 */
        if (isMatchRowVisible(container, row)) return;
        container.scrollTo({ behavior: 'smooth', top: computeMatchScrollTop(container, row) });
        /**
         * 平滑滚动可能被「展开卡片引起的页高变化」打断，长距离滚动也未必按预期到位。
         * 这里跟踪 scrollTop：平滑滚动启动需要几帧，故先给一段宽限期，
         * 之后连续若干帧不再变化即视为动画结束或被打断；此时命中行仍在视口外就按最新布局落位。
         */
        const START_GRACE_FRAMES = 10;
        const STILL_FRAMES = 6;
        const MAX_FRAMES = 180;
        let lastTop = container.scrollTop;
        let stillFrames = 0;
        let frames = 0;
        const settleCheck = () => {
          if (!container.isConnected || !row.isConnected) return;
          if (isMatchRowVisible(container, row)) return;
          frames += 1;
          if (frames > START_GRACE_FRAMES) {
            if (container.scrollTop === lastTop) {
              stillFrames += 1;
            } else {
              lastTop = container.scrollTop;
              stillFrames = 0;
            }
            if (stillFrames >= STILL_FRAMES) {
              container.scrollTop = computeMatchScrollTop(container, row);
              return;
            }
          }
          if (frames <= MAX_FRAMES) requestAnimationFrame(settleCheck);
        };
        requestAnimationFrame(settleCheck);
      };
      nextTick(scroll);
    };

    /** 命中项翻页后滚动定位到新的当前命中行 */
    watch(
      () => timeline.value.activeMatchSpanId.value,
      () => scrollToActiveMatch()
    );

    // 等卡片渲染后，从同一个滚动容器注册所有 View 卡片里的关联 Trace。
    watch(
      [traceContextScrollRef, timeline, () => timeline.value.cards.value],
      ([container, ctx]) => ctx.observeRows(container),
      { flush: 'post' }
    );

    /** 链路上下文打开的嵌套抽屉，复用本组件定义递归渲染 */
    const ChildSlider = getCurrentInstance()?.type as unknown as
      | FunctionalComponent<Record<string, unknown>>
      | undefined;

    watch(
      () => props.context,
      () => {
        childShow.value = false;
        childContext.value = null;
        /** 切换到其他 Span 时关闭上一层 Trace 详情，避免展示上一个 Span 的关联 Trace */
        traceSliderShow.value = false;
        activeTraceInfo.value = null;
        /** 切换记录时原始数据视图回到常规详情 */
        showOriginData.value = false;
        /** 嵌套抽屉被替换成另一个 Span 时，与首次打开一致展示默认 Tab（会话层级为时间轴） */
        if (props.nested) {
          activeTab.value = isSession.value ? RumDetailTabEnum.TRACE_CONTEXT : RumDetailTabEnum.BASIC;
        }
      }
    );

    /** 抽屉打开时按层级决定默认 tab（会话层级为时间轴）；关闭后重置交互态，避免下次打开残留；嵌套抽屉复用本组件同样生效 */
    watch(
      () => props.isShow,
      show => {
        if (show) {
          activeTab.value = isSession.value ? RumDetailTabEnum.TRACE_CONTEXT : RumDetailTabEnum.BASIC;
          return;
        }
        activeTab.value = RumDetailTabEnum.BASIC;
        keywords.value = {};
        traceContext.updateSearchValues([]);
        traceContext.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        traceContext.collapseSameTypes.value = true;
        traceContext.collapseActionChildren.value = true;
        sessionTimeline.updateSearchValues([]);
        sessionTimeline.filterCategory.value = RumTimelineFilterCategoryEnum.ALL;
        sessionTimeline.collapseSameTypes.value = true;
        sessionTimeline.collapseActionChildren.value = true;
        /** 清空两套时间轴的「排序模式」卡片，下次打开恢复「连续同类事件」合并 */
        traceContext.clearEventSorting();
        sessionTimeline.clearEventSorting();
        locateSignal.value = 0;
        locateActive.value = false;
        errorStackLocateSignal.value = 0;
        traceSliderShow.value = false;
        activeTraceInfo.value = null;
        showOriginData.value = false;
      }
    );

    const handleCopyTraceId = () => {
      copyText(originData.value.links?.[0]?.trace_id);
    };

    const openTraceSlider = (info: IRumTraceInfo | null) => {
      if (!info) return;
      activeTraceInfo.value = info;
      traceSliderShow.value = true;
    };

    const handleJumpTrace = () => {
      openTraceSlider(traceInfo.value);
    };

    /** 链路上下文行内的「关联 Trace」：所属应用随链路上下文一起检索好，点击直接打开 */
    const handleTimelineTraceClick = (trace: IRumTraceInfo) => {
      openTraceSlider(trace);
    };

    const handleTimelineSpanClick = (span: IRumTimelineSpanVM) => {
      if (!props.context) return;
      /** 时间轴行统一按 Span 语义取数，避免继承上一层抽屉的层级 */
      const context: IRumDetailContext = {
        ...props.context,
        record_id: span.spanId,
        span_type: span.spanType,
        mode: RumModeEnum.SPAN,
      };
      if (props.nested) {
        emit('spanOpen', context);
        return;
      }
      childContext.value = context;
      childShow.value = true;
    };

    /** 链路上下文头部点击「View 详情」，与 Span 行点击一致打开嵌套抽屉 */
    const handleTimelineViewClick = (view: IRumTimelineViewVM) => {
      if (!props.context) return;
      const context: IRumDetailContext = {
        ...props.context,
        record_id: view.spanId,
        span_type: 'view',
        mode: RumModeEnum.SPAN,
      };
      if (props.nested) {
        emit('spanOpen', context);
        return;
      }
      childContext.value = context;
      childShow.value = true;
    };

    /** 顶部标题栏的会话 / 页面入口：打开所在层级的详情抽屉，只按点击的 ID 取数 */
    const handleJumpLinkClick = (link: { id: RumModeType; value: string }) => {
      if (!props.context) return;
      const context: IRumDetailContext = {
        ...props.context,
        record_id: link.value,
        span_type: link.id,
        mode: link.id,
      };
      if (props.nested) {
        emit('spanOpen', context);
        return;
      }
      childContext.value = context;
      childShow.value = true;
    };

    /**
     * @description 渲染当前记录的标题及可用操作，只有列表行详情允许切换相邻记录。
     * @returns 详情抽屉的标题栏节点
     */
    function renderTitle() {
      return (
        <SliderHeader
          v-slots={{
            title: () => (
              <div class='rum-detail-title'>
                <span class='title-text'>{detailTitle.value}</span>
                {recordId.value ? (
                  <>
                    <span class='title-sub'>
                      <span class='sub-divider' />
                      <span class='sub-text'>{`${recordIdLabel.value}: ${recordId.value}`}</span>
                    </span>
                    {/* 分享链接只还原列表侧的详情上下文，嵌套抽屉不提供 */}
                    {props.nested ? null : (
                      <span class='title-share'>
                        <TemporaryShareNew
                          icon='icon-copy-link'
                          tooltipPlacement='bottom'
                          type='rum'
                        />
                      </span>
                    )}
                  </>
                ) : null}
                {/* 会话 / 页面入口：点击打开所在层级的详情抽屉，不再生成检索条件 */}
                {jumpLinks.value.length ? (
                  <span class='title-jumps'>
                    {jumpLinks.value.map(link => (
                      <span
                        key={link.id}
                        class='title-jump'
                        onClick={() => handleJumpLinkClick(link)}
                      >
                        {link.label}
                        <i class='icon-monitor icon-Jump title-jump-icon' />
                      </span>
                    ))}
                  </span>
                ) : null}
              </div>
            ),
            actions: () => (
              <div class='btn-group-item origin-data-switch'>
                <Switcher
                  modelValue={showOriginData.value}
                  size='small'
                  theme='primary'
                  onUpdate:modelValue={(value: string | number | boolean) => {
                    showOriginData.value = !!value;
                  }}
                />
                <span
                  class='btn-text origin-data-switch-text'
                  onClick={() => {
                    showOriginData.value = !showOriginData.value;
                  }}
                >
                  {t('原始数据')}
                </span>
              </div>
            ),
          }}
          buttons={props.nested || !props.showRecordNavigation ? ['fullscreen'] : ['fullscreen', 'previous', 'next']}
          isFullscreen={isFullscreen.value}
          onFullscreen={fullscreen => {
            isFullscreen.value = fullscreen;
          }}
          onNext={() => {
            emit('next');
          }}
          onPrevious={() => {
            emit('previous');
          }}
        />
      );
    }

    function renderTabs() {
      const tabs = [
        { id: RumDetailTabEnum.BASIC, icon: 'icon-mc-list', label: t('基础信息') },
        {
          id: RumDetailTabEnum.TRACE_CONTEXT,
          icon: isSession.value ? 'icon-timeline' : 'icon-Tracing',
          label: isSession.value ? t('时间轴') : t('链路上下文'),
        },
      ];
      return (
        <div class='rum-detail-tabs'>
          {tabs.map(tab => (
            <div
              key={tab.id}
              class={{ 'detail-tab': true, 'is-active': activeTab.value === tab.id }}
              onClick={() => {
                activeTab.value = tab.id;
              }}
            >
              <i class={`icon-monitor ${tab.icon}`} />
              {tab.label}
            </div>
          ))}
        </div>
      );
    }

    /** 标题区：渲染在滚动卡片内顶部，随内容一起滚出视野 */
    function renderHeader() {
      return (
        <DetailHeader
          data={headerVM.value}
          onCopy={() => copyText(JSON.stringify(originData.value, null, 2))}
          onItemClick={(key, value) => emit('conditionAdd', key, value)}
        />
      );
    }

    function renderBasicInfo() {
      /** 会话层级无关联 Trace 提示；「会话概况」区块由接口 key_info 下发，其余 span 区块按类型渲染 */
      return (
        <div class='rum-detail-card'>
          {renderHeader()}
          {renderTabs()}
          <div class='rum-detail-basic-content'>
            {!isSession.value && isXhrOrFetch.value && traceInfo.value ? (
              <Alert
                class='related-trace-alert'
                v-slots={{
                  title: () => (
                    <div class='related-trace-alert-content'>
                      <span>{t('已有关联 Trace：')}</span>
                      <span>{originData.value.links?.[0]?.trace_id || '--'}</span>
                      <i
                        class='icon-monitor icon-mc-copy copy-icon'
                        v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
                        onClick={handleCopyTraceId}
                      />
                      <Button
                        class='jump-btn'
                        theme='primary'
                        text
                        onClick={handleJumpTrace}
                      >
                        {t('查看 Trace 详情')}
                        <i class='icon-monitor icon-fenxiang' />
                      </Button>
                    </div>
                  ),
                }}
                theme='info'
              />
            ) : null}
            <DetailSections sections={sectionVMs.value} />
            <OriginDataPanel
              blocks={blocks.value}
              keywords={keywords.value}
              locateSignal={errorStackLocateSignal.value}
              onConditionAdd={(key, value) => emit('conditionAdd', key, value)}
              onCopy={copyText}
              onUpdate:keyword={(blockKey, value) => {
                keywords.value = { ...keywords.value, [blockKey]: value };
              }}
            />
          </div>
        </div>
      );
    }

    /** 第二个 Tab：会话层级渲染会话事件时间轴，其余渲染链路上下文，两者共用同一套筛选与卡片组件 */
    function renderTimeline() {
      const ctx = timeline.value;
      /** 会话时间轴按会话取数，链路上下文按 View 取数 */
      const scope = isSession.value ? 'session' : 'view';
      return (
        <div class='rum-detail-timeline'>
          <div
            ref={setTraceContextScrollRef}
            class='rum-detail-card'
          >
            {renderHeader()}
            {renderTabs()}
            <TimelineFilterBar
              onUpdate:filterBarRef={el => {
                timelineFilterBarRef.value = el;
              }}
              category={ctx.filterCategory.value}
              collapseActionChildren={ctx.collapseActionChildren.value}
              collapseSameTypes={ctx.collapseSameTypes.value}
              durationText={ctx.durationText.value}
              ellipsis={ctx.ellipsis.value}
              matchCount={ctx.matchCount.value}
              activeMatchIndex={ctx.activeMatchIndex.value}
              scope={scope}
              searchData={ctx.searchKeyOptions}
              searchValues={ctx.searchValues.value}
              sort={ctx.sortOrder.value}
              onUpdate:category={value => {
                ctx.filterCategory.value = value;
              }}
              onUpdate:collapseActionChildren={value => {
                ctx.collapseActionChildren.value = value;
              }}
              onUpdate:collapseSameTypes={value => {
                ctx.collapseSameTypes.value = value;
              }}
              onUpdate:ellipsis={value => {
                ctx.ellipsis.value = value;
              }}
              onUpdate:searchValues={value => {
                ctx.updateSearchValues(value);
              }}
              onUpdate:sort={value => {
                ctx.sortOrder.value = value;
              }}
              onNextMatch={ctx.nextMatch}
              onPrevMatch={ctx.prevMatch}
            />
            <TimelineViewList
              filterBarRef={timelineFilterBarRef.value}
              activeMatchSpanId={ctx.activeMatchSpanId.value}
              beginText={ctx.beginDateText.value}
              cards={ctx.cards.value}
              ellipsis={ctx.ellipsis.value}
              endText={ctx.endDurationText.value}
              error={ctx.error.value}
              hasFilter={ctx.hasFilter.value}
              loading={ctx.loading.value}
              locateActive={locateActive.value}
              locateSignal={locateSignal.value}
              sort={ctx.sortOrder.value}
              spanType={isSession.value ? RumModeEnum.SESSION : spanType.value}
              onFold={ctx.handleToggleFold}
              onSortChange={(cardKey, field, order) => ctx.setEventSorting(cardKey, field, order)}
              onSpanClick={handleTimelineSpanClick}
              onTraceClick={handleTimelineTraceClick}
              onViewClick={handleTimelineViewClick}
            />
          </div>
          {/* 定位当前：悬浮在内容区右下角，不随内容滚动 */}
          {canLocateCurrent.value ? (
            <button
              class='locate-current-btn'
              type='button'
              onClick={handleLocateCurrent}
            >
              <i class='icon-monitor icon-dingwei1' />
              <span class='locate-current-text'>
                {t('定位')}
                <br />
                {t('当前')}
              </span>
            </button>
          ) : null}
        </div>
      );
    }

    function renderContent() {
      if (loading.value) {
        return <DetailSkeleton />;
      }
      if (!detail.value) {
        return (
          <Exception
            class='detail-empty'
            description={t('查询详情失败，请稍后重试')}
            scene='part'
            type='empty'
          />
        );
      }
      /** 原始数据视图：整体替换常规详情区（含公共信息与 Tab），关闭后恢复原详情 */
      if (showOriginData.value) {
        return (
          <div class='rum-detail-origin-json'>
            <span
              class='icon-monitor icon-mc-copy origin-json-copy'
              v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
              onClick={() => copyText(JSON.stringify(originData.value, null, 2))}
            />
            <div class='origin-json-scroll'>
              <VueJsonPretty data={originData.value} />
            </div>
          </div>
        );
      }
      return activeTab.value === RumDetailTabEnum.TRACE_CONTEXT ? renderTimeline() : renderBasicInfo();
    }

    /** 链路上下文打开的嵌套抽屉，嵌套抽屉自身不再渲染下一层 */
    function renderChildSlider() {
      if (props.nested || !ChildSlider) return null;
      return (
        <ChildSlider
          context={childContext.value}
          fields={props.fields}
          isShow={childShow.value}
          mode={props.mode}
          retrievalFieldNames={props.retrievalFieldNames}
          nested
          onConditionAdd={(key: string, value: string) => emit('conditionAdd', key, value)}
          onSpanOpen={(context: IRumDetailContext) => {
            childContext.value = context;
          }}
          onUpdate:isShow={(value: boolean) => {
            childShow.value = value;
            if (!value) childContext.value = null;
          }}
        />
      );
    }

    /** 关联 Trace 的详情侧栏：叠在本抽屉之上，层级由 TraceSlider 自身的 z-index 保证 */
    function renderTraceSlider() {
      return (
        <TraceSlider
          appName={activeTraceInfo.value?.app_name || ''}
          bizId={activeTraceInfo.value?.bk_biz_id ?? originData.value.bk_biz_id ?? window.cc_biz_id}
          isShow={traceSliderShow.value}
          traceId={activeTraceInfo.value?.trace_id || ''}
          onSliderClose={() => {
            traceSliderShow.value = false;
            activeTraceInfo.value = null;
          }}
        />
      );
    }

    return () => (
      <Sideslider
        width={isFullscreen.value ? '100%' : '80%'}
        class={isSession.value ? 'rum-span-detail-slider rum-session-detail-slider' : 'rum-span-detail-slider'}
        v-slots={{
          header: renderTitle,
          default: () => (
            <div class='rum-detail-body'>
              {renderContent()}
              {renderChildSlider()}
              {renderTraceSlider()}
            </div>
          ),
        }}
        isShow={props.isShow}
        renderDirective='if'
        transfer={true}
        onUpdate:isShow={value => emit('update:isShow', value)}
      />
    );
  },
});

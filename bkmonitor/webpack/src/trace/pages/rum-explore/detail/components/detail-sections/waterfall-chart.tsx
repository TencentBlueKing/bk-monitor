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
  defineComponent,
  onBeforeUnmount,
  shallowRef,
  Teleport,
  useTemplateRef,
  watch,
  watchEffect,
} from 'vue';
import type { PropType } from 'vue';

import { useI18n } from 'vue-i18n';

import { useHoverInfo } from '../../composables/use-hover-info';
import { RATING_META } from '../../constants';
import HoverInfo from '../hover-info/hover-info';
import { formatDuration } from '@/components/trace-view/utils/date';

import type { IRumWaterfallGroupVM, IRumWaterfallMarkerVM, IRumWaterfallRowVM, IRumWaterfallVM } from '../../typings';

import './waterfall-chart.scss';

/** marker 标签的文本测量字号，与 scss 中 .marker-tag 保持一致 */
const MARKER_TAG_FONT = '700 10px "Microsoft YaHei", "PingFang SC", Arial, sans-serif';
/** marker 标签左右 padding（8px）与 border（4px）合计宽度（px） */
const MARKER_TAG_EXTRA = 12;
/** 文本宽度测量余量（px），补偿 canvas 字体与实际渲染字体的差异 */
const MARKER_TEXT_BUFFER = 4;
/** 单个标签占用的行高（px）：18px 胶囊体 + 上下各 2px 白色外描边 = 整体 22px，与设计稿的 22px 标签行一致 */
const MARKER_TAG_ROW = 22;
/** 标签向上避让时的行间步进（px），胶囊 22px + 2px 间隙 */
const MARKER_TAG_STEP = 24;
/** 同一落点上标签的视觉顺序：TTFB 上、LCP 下，未登记的时间点垫底；同时决定放置先后，LCP 最先放置以贴近时间线 */
const MARKER_STACK_WEIGHT: Record<string, number> = { TTFB: 0, FCP: 1, LCP: 2 };
/** 时间刻度最小像素间距，保证相邻标签不重叠 */
const AXIS_TICK_MIN_SPACING = 80;
/** 时间刻度数量上限，防止时长 / 步长异常时刻度爆炸 */
const AXIS_TICK_MAX_COUNT = 100;
/** 指向时间线的下三角半宽（px），对应 scss 中 6px 宽 / 3px 高的箭头 */
const MARKER_ARROW_HALF = 3;
/** marker 标签白色描边宽度（px），对应 scss 中 2px border，吸附时需计入气泡越过时间线的距离 */
const MARKER_TAG_BORDER = 2;
/** marker 标签圆角半径（px），对应 scss 中 4px border-radius，吸附时三角需避开圆角处的底边弧线 */
const MARKER_TAG_RADIUS = 4;

/** 顶部 marker 标签的布局结果，位置与箭头偏移由 canvas 文本测量推导 */
interface IMarkerTagLayout {
  /** 是否右缘吸附（时间点贴近右边界） */
  anchorRight: boolean;
  /** 下三角相对标签左缘的偏移（px） */
  arrowOffset: number;
  color?: string;
  /** 是否渲染指向时间线的下三角，仅组内最底部标签为 true */
  hasArrow: boolean;
  hover?: IRumWaterfallMarkerVM['hover'];
  key: string;
  label: string;
  /** 左缘定位（px），右缘吸附时为 undefined */
  left?: number;
  percent: number;
  /** 右缘定位（px），仅右缘吸附时存在 */
  right?: number;
  top: number;
  valueText: string;
}

let textMeasureCtx: CanvasRenderingContext2D | null | undefined;

/** 测量 marker 标签文本宽度，canvas 不可用时按字符数估算 */
function measureTextWidth(text: string): number {
  if (textMeasureCtx === undefined) {
    textMeasureCtx = typeof document === 'undefined' ? null : document.createElement('canvas').getContext('2d');
  }
  if (!textMeasureCtx) return text.length * 6 + MARKER_TEXT_BUFFER;
  textMeasureCtx.font = MARKER_TAG_FONT;
  return textMeasureCtx.measureText(text).width + MARKER_TEXT_BUFFER;
}

/** 取不小于 value 的最小「1 / 2 / 5 × 10^k」步长，让刻度标签落在整数上 */
function niceStep(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(value));
  for (const base of [1, 2, 5]) {
    if (magnitude * base >= value) return magnitude * base;
  }
  return magnitude * 10;
}

/**
 * 请求时序瀑布图：顶部名称 / 耗时 / 时间刻度表头，左侧阶段名与耗时定宽、右侧轨道按百分比定位色块。
 * TTFB / FCP / LCP 等时间点在顶部渲染为胶囊标签，并由贯穿表头与阶段行的竖线标出所在位置。
 * complex（View）风格额外渲染表头；连接复用阶段合并成一条说明线而不单独占行。
 */
export default defineComponent({
  name: 'RumWaterfallChart',
  props: {
    data: {
      type: Object as PropType<IRumWaterfallVM | null>,
      default: null,
    },
    /** 是否展示 complex 风格的内部标题与评级图例；嵌进同名 Tab 时改由 tab 栏承担，整体隐藏 */
    showTitle: {
      type: Boolean,
      default: true,
    },
  },
  setup(props) {
    const { t } = useI18n();

    const hoverInfoRef = useTemplateRef<HTMLDivElement>('hoverInfo');
    /** hover 标题时展示 hover-info 卡片，无 hover 数据的元素不加事件 */
    const { hoverBindings, hoverData } = useHoverInfo();

    /**
     * 鼠标悬停刻度：记录光标的视口 x 与图表竖向范围（视口 top / height），
     * 移出轨道或落在左侧列时为 null。用视口坐标是因为悬停层 teleport 到 body，
     * 避免被外层 .section-body.is-bordered 的 overflow: hidden 裁掉气泡。
     */
    const hoverTick = shallowRef<null | { height: number; text: string; top: number; x: number }>(null);

    /** complex（View）风格开关：与请求时序共用表格结构，仅容器与表头样式不同 */
    const isComplex = computed(() => props.data?.behavior === 'complex');

    /** 是否有指标时间点（TTFB / FCP / LCP 等）：无时间点时评级图例无可指向对象，不展示 */
    const hasMarkers = computed(() => Boolean(props.data?.markers?.length));

    /** 观察元素实际宽度：标签防溢出布局与刻度分布都依赖它 */
    const createWidthRef = (getEl: () => HTMLDivElement | null) => {
      const width = shallowRef(0);
      watchEffect(onCleanup => {
        const el = getEl();
        if (!el || typeof ResizeObserver === 'undefined') return;
        width.value = el.clientWidth;
        const observer = new ResizeObserver(entries => {
          width.value = Math.round(entries[0].contentRect.width);
        });
        observer.observe(el);
        onCleanup(() => observer.disconnect());
      });
      return width;
    };

    const tagsTrackRef = useTemplateRef<HTMLDivElement>('tagsTrack');
    const axisTrackRef = useTemplateRef<HTMLDivElement>('axisTrack');
    const tagsTrackWidth = createWidthRef(() => tagsTrackRef.value);
    const axisTrackWidth = createWidthRef(() => axisTrackRef.value);

    /**
     * marker 标签：同一竖线上的时间点聚成一组、组内按 TTFB > FCP > LCP 自上而下排列，
     * 每组整体下沉使最底部标签都紧贴时间线，相邻组横向重叠时直接叠放（hover 时该标签提到最上层）。
     */
    const markerLayout = computed(() => {
      const trackWidth = tagsTrackWidth.value;
      const groupMap = new Map<number, IRumWaterfallMarkerVM[]>();
      for (const marker of props.data?.markers ?? []) {
        const group = groupMap.get(marker.percent) ?? [];
        group.push(marker);
        groupMap.set(marker.percent, group);
      }
      const maxCount = Math.max(1, ...Array.from(groupMap.values(), group => group.length));
      const tags: IMarkerTagLayout[] = [];
      for (const [percent, group] of Array.from(groupMap.entries()).sort(([a], [b]) => a - b)) {
        const sorted = group
          .slice()
          .sort(
            (markerA, markerB) =>
              (MARKER_STACK_WEIGHT[markerA.key] ?? Number.MAX_SAFE_INTEGER) -
              (MARKER_STACK_WEIGHT[markerB.key] ?? Number.MAX_SAFE_INTEGER)
          );
        const center = (percent / 100) * trackWidth;
        sorted.forEach((marker, index) => {
          const tagWidth = measureTextWidth(`${marker.label} ${marker.valueText}`) + MARKER_TAG_EXTRA;
          const halfWidth = tagWidth / 2;
          /**
           * 时间点贴近右边界时改为「右缘吸附」：气泡右缘对齐三角右缘（时间线 + 半箭头宽），
           * 三角固定在时间线上、气泡右缘覆盖住它。tagWidth 是 canvas 估算值（略大于实际渲染宽度），
           * 若仍按左缘夹取会让气泡右缘落在时间线左侧、三角与气泡之间露出缝隙，故改由气泡去靠近三角。
           */
          const anchorRight = trackWidth > 0 && center - halfWidth >= 0 && center + halfWidth > trackWidth;
          /**
           * 吸附时气泡边缘越过时间线的距离：半箭头宽 + 白描边宽 + 圆角半径。
           * 三角必须落在气泡底边的直线段上，贴着圆角会让三角与气泡边缘之间露出缝隙。
           */
          const anchorInset = MARKER_ARROW_HALF + MARKER_TAG_BORDER + MARKER_TAG_RADIUS;
          /**
           * 时间点贴近左边界时改为「左缘吸附」：气泡左缘对齐三角左缘（时间线 - anchorInset），
           * 三角固定在时间线上、气泡本体从三角左缘向右展开。若仍把左缘夹到轨道起点，
           * 三角中心会落在气泡 border-box 左缘、一半露在气泡外侧，时间点为 0 时最明显。
           */
          const anchorLeft = trackWidth > 0 && !anchorRight && center - halfWidth < 0;
          const left = anchorRight
            ? undefined
            : anchorLeft
              ? center - anchorInset
              : trackWidth > 0
                ? Math.min(Math.max(center - halfWidth, 0), Math.max(trackWidth - tagWidth, 0))
                : 0;
          /** 组内整体下沉：组内最短的组也贴时间线，缺失的行留在组上方 */
          tags.push({
            key: marker.key,
            color: marker.color,
            hover: marker.hover,
            label: marker.label,
            valueText: marker.valueText,
            percent: marker.percent,
            left,
            /**
             * 右缘对齐三角右缘：气泡 border-box 右缘 = 时间线 + anchorInset，
             * 使气泡可见本体（border-box 内缩 2px 描边后）的底边直线段仍覆盖住三角最右端
             */
            right: anchorRight ? trackWidth - center - anchorInset : undefined,
            top: (maxCount - sorted.length + index) * MARKER_TAG_STEP,
            /**
             * 左缘吸附时左缘定位为「时间线 - anchorInset」（可在轨道起点左侧），
             * 三角相对气泡左缘偏移 anchorInset 后重新落回时间线，整体收在气泡底边直线段内
             */
            arrowOffset: anchorRight ? 0 : anchorLeft ? anchorInset : Math.max(center - (left ?? 0), 0),
            anchorRight,
            /** 组内最底部标签指向自身竖线，上方标签不画箭头 */
            hasArrow: index === sorted.length - 1,
          });
        });
      }
      return {
        tags,
        /** 标签行高度随最大堆叠数自适应，最底部 22px 与时间线相接 */
        height: (maxCount - 1) * MARKER_TAG_STEP + MARKER_TAG_ROW,
      };
    });

    /** 时间刻度：按轨道宽度取合适步长，标签为累计时间（0 不拼单位） */
    const axisTicks = computed(() => {
      const trackWidth = axisTrackWidth.value;
      const total = Number(props.data?.durationTotal) || 0;
      const unit = props.data?.unit || 'us';
      if (!trackWidth || total <= 0) return [];
      const intervalCount = Math.max(1, Math.floor(trackWidth / AXIS_TICK_MIN_SPACING));
      const step = niceStep(total / intervalCount);
      const ticks: Array<{ label: string; percent: number }> = [];
      for (let time = 0; time <= total && ticks.length < AXIS_TICK_MAX_COUNT; time += step) {
        ticks.push({
          percent: Math.min((time / total) * 100, 100),
          label: time === 0 ? '0' : formatDuration(time, '', 2, unit).replace(/ /g, ''),
        });
      }
      return ticks;
    });

    const bodyRef = useTemplateRef<HTMLDivElement>('waterfallBody');
    /** 最近一次指针视口坐标：滚动 / 缩放时据此在指针不动的情况下重算刻度 */
    const lastPointer = { x: 0, y: 0 };

    /**
     * 由指针视口坐标换算悬停刻度：横向按轨道换算百分比与累计时间，竖向取图表主体范围；
     * 指针落在轨道外的左侧名称 / 耗时列，或已纵向移出图表主体时隐藏。
     */
    const updateHoverTick = (clientX: number, clientY: number) => {
      const trackRect = axisTrackRef.value?.getBoundingClientRect();
      const bodyRect = bodyRef.value?.getBoundingClientRect();
      if (!trackRect?.width || !bodyRect) {
        hoverTick.value = null;
        return;
      }
      const percent = ((clientX - trackRect.left) / trackRect.width) * 100;
      if (percent < 0 || percent > 100 || clientY < bodyRect.top || clientY > bodyRect.bottom) {
        hoverTick.value = null;
        return;
      }
      const unit = props.data?.unit || 'us';
      const time = (percent / 100) * (Number(props.data?.durationTotal) || 0);
      hoverTick.value = {
        x: clientX,
        top: bodyRect.top,
        height: bodyRect.height,
        text: time === 0 ? '0' : formatDuration(time, '', 2, unit).replace(/ /g, ''),
      };
    };

    const handleTrackMove = (event: MouseEvent) => {
      lastPointer.x = event.clientX;
      lastPointer.y = event.clientY;
      updateHoverTick(event.clientX, event.clientY);
    };

    /**
     * 悬停期间监听滚动与窗口缩放：详情内容滚动不会触发 mouseleave，光标不动时视口坐标的浮层会与图表错位，
     * 因此用最近一次指针位置重算；指针已随滚动离开图表主体时 updateHoverTick 会隐藏刻度。
     * 用捕获阶段监听 document 的 scroll 以覆盖详情卡片等任意内层滚动容器。
     */
    const handleViewportChange = () => {
      if (!hoverTick.value) return;
      updateHoverTick(lastPointer.x, lastPointer.y);
    };
    watch(hoverTick, tick => {
      if (tick) {
        document.addEventListener('scroll', handleViewportChange, true);
        window.addEventListener('resize', handleViewportChange);
      } else {
        document.removeEventListener('scroll', handleViewportChange, true);
        window.removeEventListener('resize', handleViewportChange);
      }
    });
    onBeforeUnmount(() => {
      document.removeEventListener('scroll', handleViewportChange, true);
      window.removeEventListener('resize', handleViewportChange);
    });

    /** 顶部标签行：TTFB / FCP / LCP 等时间点的胶囊标签，分组紧贴时间线，重叠时叠放、hover 提到最上层 */
    const renderTags = () =>
      markerLayout.value.tags.length ? (
        <div
          style={{ height: `${markerLayout.value.height}px` }}
          class='waterfall-tags'
        >
          <div
            ref='tagsTrack'
            class='tags-track'
          >
            {markerLayout.value.tags.map(tag => (
              <span
                key={tag.key}
                style={{
                  '--tag-color': tag.color,
                  '--tag-arrow-left': `${tag.arrowOffset}px`,
                  left: tag.left === undefined ? undefined : `${tag.left}px`,
                  right: tag.right === undefined ? undefined : `${tag.right}px`,
                  top: `${tag.top}px`,
                }}
                class={['marker-tag', { 'has-arrow': tag.hasArrow, 'anchor-right': tag.anchorRight }]}
                {...hoverBindings(hoverInfoRef.value, tag.hover)}
              >
                <span class='marker-tag-label'>{tag.label}</span>
                <span class='marker-tag-value'>{tag.valueText}</span>
              </span>
            ))}
          </div>
        </div>
      ) : null;

    /** 表头：名称 / 耗时两列与右侧时间刻度，列宽与阶段行保持一致 */
    const renderHead = () => (
      <div class='waterfall-head'>
        <span class='head-col head-name'>{t('名称')}</span>
        <span class='head-col head-duration'>{t('耗时')}</span>
        <div class='head-axis'>
          <div
            ref='axisTrack'
            class='axis-track'
          >
            {axisTicks.value.map(tick => (
              <span
                key={tick.percent}
                style={{ left: `${tick.percent}%` }}
                class={['axis-tick', { 'is-end': tick.percent >= 100 }]}
              >
                <span class='axis-tick-label'>{tick.label}</span>
                <span class='axis-tick-line' />
              </span>
            ))}
          </div>
        </div>
      </div>
    );

    /** 竖线层：贯穿表头与阶段行，同一落点只渲染一条，颜色取该落点首个时间点的评级色 */
    const markerLines = computed(() => {
      const lineMap = new Map<number, { color?: string; percent: number }>();
      for (const tag of markerLayout.value.tags) {
        if (!lineMap.has(tag.percent)) lineMap.set(tag.percent, { percent: tag.percent, color: tag.color });
      }
      return Array.from(lineMap.values());
    });

    const renderLines = () =>
      markerLines.value.length ? (
        <div class='waterfall-lines'>
          {markerLines.value.map(line => (
            <span
              key={line.percent}
              style={{ left: `${line.percent}%`, '--marker-color': line.color }}
              class={['marker-line', { 'is-end': line.percent >= 100 }]}
            />
          ))}
        </div>
      ) : null;

    /**
     * 悬停刻度层：贯穿全图的虚线随光标左右移动，顶部气泡展示光标处累计时间，移出轨道时整层不渲染。
     * teleport 到 body 并用视口坐标 fixed 定位，避免被外层 overflow: hidden 的卡片裁掉气泡。
     */
    const renderHoverTick = () =>
      hoverTick.value ? (
        <Teleport to='body'>
          <div
            style={{
              left: `${hoverTick.value.x}px`,
              top: `${hoverTick.value.top}px`,
              height: `${hoverTick.value.height}px`,
            }}
            class='waterfall-hover'
          >
            <span class='hover-line' />
            <span class='hover-tooltip'>{hoverTick.value.text}</span>
          </div>
        </Teleport>
      ) : null;

    /** 单行阶段：左侧阶段名与耗时定宽，右侧轨道按百分比放色块 */
    const renderRow = (row: IRumWaterfallRowVM) => (
      <div
        key={row.key}
        class='waterfall-row'
      >
        <span
          class='row-label'
          {...hoverBindings(hoverInfoRef.value, row.hover)}
        >
          <span class='text'>{row.label}</span>
        </span>
        <span
          class='row-duration'
          v-overflow-tips={{ placement: 'bottom' }}
        >
          {row.durationText}
        </span>
        <div class='row-track'>
          <span
            style={{
              left: `${row.startPercent}%`,
              width: `${row.durationPercent}%`,
              backgroundColor: row.color,
            }}
            class='row-block'
          />
        </div>
      </div>
    );

    /** 组标题：居左文字 + 灰色横线，alias 为空时不渲染 */
    const renderGroupTitle = (title: string) => (
      <div class='waterfall-group-title'>
        <span class='group-title-text'>{title}</span>
        <span class='group-title-line' />
      </div>
    );

    /** 连接复用说明：合并掉 DNS / TCP / TLS 后紧跟组内首行展示，组内无可展示行时单独占一行 */
    const renderMergedTip = (group: IRumWaterfallGroupVM) =>
      group.mergedNames?.length ? (
        <div
          key={`merged-tip_${group.key}`}
          class='waterfall-merged-tip'
        >
          <span class='tip-line' />
          <span class='tip-text'>{`${t('连接复用')}：`}</span>
          <span class='tip-names'>
            {group.mergedNames.map((name, index) => [
              index > 0 && <span key={`、${name}`}>、</span>,
              <span
                key={`name_${name}`}
                class='tip-name'
              >
                {name}
              </span>,
            ])}
          </span>
          <span class='tip-line' />
        </div>
      ) : null;

    const renderWaterfall = () => {
      const { data } = props;
      return (
        <div class='rum-waterfall-card'>
          {renderTags()}
          <div
            ref='waterfallBody'
            class='waterfall-body'
            onMousemove={handleTrackMove}
            onMouseleave={() => (hoverTick.value = null)}
          >
            {renderHead()}
            <div class='rum-waterfall-wrap'>
              {data.groups.map(group => (
                <div
                  key={group.key}
                  class='waterfall-group'
                >
                  {group.alias ? renderGroupTitle(group.alias) : null}
                  {group.rows.length
                    ? group.rows.map((row, index) => [
                        renderRow(row),
                        /** 连接复用说明紧跟在组内首行之后，对应被合并的阶段原先的位置 */
                        index === 0 ? renderMergedTip(group) : null,
                      ])
                    : /** 组内阶段全被合并时不剩可见行，说明仍需展示，否则整段丢失只剩空组 */
                      renderMergedTip(group)}
                </div>
              ))}
            </div>
            {renderLines()}
            {renderHoverTick()}
          </div>

          {data.milestones?.length > 0 && (
            <div class='milestones-wrap'>
              <div class='milestones-wrap-title'>{t('累计里程碑')}</div>
              <div class='milestones-list'>
                {data.milestones.map(item => (
                  <div
                    key={item.key}
                    class='milestone-tag'
                    {...hoverBindings(hoverInfoRef.value, item.hover)}
                  >
                    <span class='milestone-tag-label'>{item.name}</span>
                    <span class='milestone-tag-value'>{item.value}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      );
    };

    return () => {
      const { data } = props;
      if (!data?.rows?.length) return null;
      return (
        <div class={['waterfall-chart', isComplex.value ? 'complex-behavior' : 'not-complex']}>
          {isComplex.value ? (
            <div class='complex-behavior-wrap'>
              {props.showTitle ? (
                <div class='complex-behavior-header'>
                  <div class='waterfall-chart-title'>{t('页面加载时序')}</div>
                  {hasMarkers.value ? (
                    <div class='waterfall-chart-status'>
                      {Object.entries(RATING_META).map(([key, meta]) => (
                        <div
                          key={key}
                          style={{ '--status-color': meta.color }}
                          class='waterfall-chart-status-item'
                        >
                          {meta.alias}
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
              {renderWaterfall()}
            </div>
          ) : (
            renderWaterfall()
          )}

          <div style='display: none'>
            <div ref='hoverInfo'>
              <HoverInfo data={hoverData.value} />
            </div>
          </div>
        </div>
      );
    };
  },
});

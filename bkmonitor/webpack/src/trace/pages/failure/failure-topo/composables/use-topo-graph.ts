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
 * rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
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

/**
 * @file 拓扑图 Graph 初始化与操作 Composable
 * @description 负责管理 FailureTopo 组件的 Graph 创建、事件绑定、渲染和 resize
 *
 * ## 职责
 * - initGraph: 创建 Graph 实例 + 注册自定义类型 + 绑定所有事件
 * - renderGraph: 渲染拓扑数据到 Graph
 * - handleResize: 窗口 resize 时重新布局和调整
 * - cleanupGraph: 组件卸载时清理 G6 相关资源（动画 + resize 监听）
 *
 * ## 依赖注入
 * - state: 从 useTopoState 接收响应式状态（含 graphInstanceRef / g6TooltipRef）
 * - data: 从 useTopoData 接收数据和函数（含 topoRawDataCache）
 * - interaction / timeline / tooltip: 各 composable 返回的能力子集
 */

import { type Ref, type ShallowRef, nextTick, watch } from 'vue';

import { type ICombo, type IG6GraphEvent, type INode, type Item, Arrow, Graph } from '@antv/g6';
import { addListener, removeListener } from '@blueking/fork-resize-detector';
import { debounce } from 'throttle-debounce';
import { useI18n } from 'vue-i18n';

import { isDirectedEdge } from '../edge-relation';
import { activeNodeDrags } from '../graph/behaviors/drag-frame';
import { clearEdgeIntervals } from '../graph/edge-animation';
import TopoLayout from '../graph/elkjs-utils';
import { clearAllG6Animations, registerAllAfterGraph, registerAllBeforeGraph } from '../graph/register-all';
import { syncRootLabels } from '../graph/root-combo-label';
import { createTruncateByTextWidth } from '../graph/topo-node';
import { topologyEdgeId } from '../snapshot-analysis';
import { canJumpByType, handleToLink } from '../utils';

import type { G6TooltipInstance } from '../types/composable';
import type { CanvasByPointResult, ErrorData, NavSelectNodeItem, TopoRawDataCache } from '../types/g6';
import type { IncidentDetailData, ITopoCombo, ITopoData, ITopoNode } from '../types/topo';
import type { TooltipCompExpose } from './use-topo-state';
import type { GraphData } from '@antv/g6';

// ============================================================================
// 类型定义
// ============================================================================

/** useTopoGraph 需要从 useTopoData 接收的数据函数子集 */
export interface TopoGraphData {
  /** 拓扑完整原始数据（格式化后的） */
  topoRawData: Ref<ITopoData | null>;
  /** 拓扑原始数据缓存（含 diff / complete） */
  topoRawDataCache: Ref<TopoRawDataCache>;
  /** 如果指定节点不在视口内，将视口移动到该节点中心 */
  moveToCenterIfNeeded: (graph: Graph, itemId: string, containerWidth: number, containerHeight: number) => void;
  /** 拓扑布局计算 */
  resolveLayout: (data: LayoutInput) => Promise<ResolveLayoutResult>;
}

/** useTopoGraph 需要从 useTopoInteraction 接收的交互函数子集 */
export interface TopoGraphInteraction {
  /** G6 默认缩放级别下限 */
  MIN_ZOOM: number;
  /** 导航选中节点计算属性 */
  navSelectNode: Ref<NavSelectNodeItem[]>;
  /** 清除高亮状态 */
  clearAllStats: () => void;
  /** 清除边状态 */
  clearEdgeState: (item: Item, highlight?: boolean) => void;
  /** 获取 combo 画布坐标包围盒边界 */
  getCanvasByPoint: (combo: ICombo) => CanvasByPointResult;
  /** 反馈根因 */
  handleFeedBack: (model: ITopoNode) => void;
  /** 画布缩放 */
  handleZoomChange: (value: number) => void;
  /** 同一时刻只保留一个节点的选中高亮 */
  highlightSelectedNode: (itemOrId?: Item | string) => void;
  /** 切换 node 清除高亮边信息 */
  setHighlightEdge: (highlight?: boolean, nodeId?: string) => void;
  /** 将所有边置于顶层 */
  toFrontAnomalyEdge: () => void;
}

/** useTopoGraph 需要从 useTopoState 接收的状态子集 */
export interface TopoGraphState {
  /** 当前选中的业务 ID 列表 */
  bkzIds: Ref<string[]>;
  /** 标记当前是否在 resize 过程中 */
  cacheResize: Ref<boolean>;
  errorData: Ref<ErrorData>;
  /** G6 Tooltip 插件实例 shallowRef（在 registerCustomTooltip 中赋值） */
  g6TooltipRef: ShallowRef<G6TooltipInstance | undefined>;
  /** G6 Graph 实例 shallowRef（在此 composable 的 initGraph 中赋值） */
  graphInstanceRef: ShallowRef<Graph | undefined>;
  /** G6 画布 DOM 容器 ref */
  graphRef: Ref<HTMLElement | null>;
  /** 事件详情数据 */
  incidentDetailData: Ref<IncidentDetailData>;
  /** 是否正在播放时间轴动画 */
  isPlay: Ref<boolean>;
  /** 是否已完成首次渲染 */
  isRenderComplete: Ref<boolean>;
  /** 缓存 resize 回调 */
  resizeCacheCallback: Ref<(() => void) | null>;
  /** 当前选中资源图的边 ID */
  resourceEdgeId: Ref<string>;
  /** 当前选中资源图的节点 ID */
  resourceNodeId: Ref<string>;
  /** 时间轴停留帧索引 */
  timelinePosition: Ref<number>;
  /** Tooltip Vue 组件实例引用 */
  tooltipCompRef: Ref<TooltipCompExpose>;
  /** 缩放级别数值 */
  zoomValue: Ref<number>;
}

/** useTopoGraph 需要从 useTopoTimeline 接收的播放函数子集 */
export interface TopoGraphTimeline {
  /** 同步嵌套 combo 显隐 */
  applyNestedComboVisibility: () => void;
  /** 同步顶层 combo 显隐 */
  applyRootComboVisibility: () => void;
  handlePositionsChanged: (event: { movedIds: Set<string> }) => void;
  /** 帧切换 */
  handleTimelineChange: (value: number, init?: boolean, keepSidePanel?: boolean) => void;
  installLayout: (latest?: ITopoData) => void;
  /** afteritemstatechange 事件回调 */
  onAnimationStateChange: () => void;
}

/** useTopoGraph 需要从 useTopoTooltip 接收的 tooltip 函数子集 */
export interface TopoGraphTooltip {
  /** 点到节点以外 — 收起钉住的卡片 */
  dismissPinnedNodeTip: () => void;
  /** Combo 鼠标进入 — 显示 label tooltip + 反馈根因文本 */
  handleComboMouseEnter: (e: IG6GraphEvent) => void;
  /** Combo 鼠标离开 — 隐藏 label tooltip + 反馈根因文本 */
  handleComboMouseLeave: (e: IG6GraphEvent) => void;
  /** 点击普通节点 — 钉住新卡片 */
  handleNodeClick: (e: IG6GraphEvent) => void;
  /** 节点鼠标进入 — 显示详情 tooltip */
  handleNodeMouseEnter: (e: IG6GraphEvent) => void;
  /** 节点鼠标离开 — 隐藏详情 tooltip */
  handleNodeMouseLeave: (e: IG6GraphEvent) => void;
  /** G6 tooltipchange 事件处理 */
  handleTooltipChange: (e: IG6GraphEvent) => void;
  /** 隐藏 combo-label-tooltip */
  hideComboLabelTooltip: () => void;
  /** 隐藏 G6 Tooltip 插件 */
  hideG6Tooltip: () => void;
  hideNodeDetailTip: () => void;
  /** 初始化 combo-label-tooltip DOM 元素 */
  initComboLabelTooltip: () => void;
  /** 初始化 node-detail-tips DOM 元素 */
  initNodeInfoTooltip: () => void;
  /** 注册自定义 G6 Tooltip 插件 */
  registerCustomTooltip: () => void;
}

export type UseTopoGraphReturn = ReturnType<typeof useTopoGraph>;

/**
 * 布局计算入参（与 use-topo-data 中 LayoutInput 等价；该类型未导出故本地复刻）
 * 完整拓扑数据 + 可选 sub_combos
 */
type LayoutInput = ITopoData & { sub_combos?: ITopoCombo[] };

// ============================================================================
// Composable
// ============================================================================

/** resolveLayout 返回结构（与 use-topo-data 中 ResolveLayoutResult 等价） */
type ResolveLayoutResult = {
  data: LayoutInput;
  latestLayout?: ITopoData;
  /** 容器布局树 */
  layouted: unknown;
};

export function useTopoGraph(
  state: TopoGraphState,
  topoData: TopoGraphData,
  interaction: TopoGraphInteraction,
  timeline: TopoGraphTimeline,
  tooltip: TopoGraphTooltip
) {
  const { t } = useI18n();
  // ---------------------------------------------------------------------------
  // Graph 实例便捷访问
  // ---------------------------------------------------------------------------

  /** 获取当前 Graph 实例（undefined 表示尚未初始化） */
  const getGraph = () => state.graphInstanceRef.value;

  /**
   * 渲染版本号：每次 renderGraph 入口自增，cleanupGraph 时再次自增。
   * 用于在异步布局完成、延迟回调执行前校验当前渲染是否仍然有效，
   * 避免组件卸载后访问已销毁 Graph，或后完成的旧渲染覆盖新渲染。
   */
  let renderVersion = 0;
  let manuallyPositioned = false;
  /** toFrontAnomalyEdge 延迟定时器句柄，cleanupGraph 时显式清理，避免卸载后触发 */
  let toFrontEdgeTimer: null | ReturnType<typeof setTimeout> = null;

  // ---------------------------------------------------------------------------
  // 渲染数据
  // ---------------------------------------------------------------------------

  /** 渲染拓扑数据到 Graph */
  const renderGraph = (renderData = topoData.topoRawDataCache.value.complete, renderComplete = false) => {
    const graph = getGraph();
    if (!graph) return;
    clearEdgeIntervals(graph.get('canvas'));
    /** 捕获当前渲染版本号；布局完成时若版本已过期或 Graph 已销毁，直接跳过，
     *  避免自动刷新/聚合等并发场景下后完成的旧渲染覆盖新渲染，或卸载后访问已销毁实例。 */
    const myVersion = ++renderVersion;
    return Promise.resolve()
      .then(() => topoData.resolveLayout(renderData))
      .then(resp => {
        if (myVersion !== renderVersion || graph.get('destroyed')) return;
        activeNodeDrags.get(graph)?.();
        const prevSelectedId =
          graph.findAllByState('node', 'highlight')[0]?.getID() ||
          graph.findAllByState('node', 'running')[0]?.getID() ||
          '';
        // G6 创建 combo 时会按子项包围盒平移后代，并原地修改传入的 model。
        // 先保存标量，再由父到子恢复坐标，保持图元与绝对路径处于同一坐标系。
        const positions = [...resp.data.combos, ...resp.data.nodes].map(({ id, x, y }) => ({ id: String(id), x, y }));
        graph.data(resp.data as GraphData);
        graph.render();
        for (const { id, x, y } of positions) {
          if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
          const item = graph.findById(id);
          const model = item?.getModel();
          if (model && (model.x !== x || model.y !== y)) graph.updateItem(item, { x, y });
        }
        timeline.installLayout(resp.latestLayout);
        const restoreId =
          (prevSelectedId && graph.findById(prevSelectedId) && prevSelectedId) || state.resourceNodeId.value;
        restoreId && graph.findById(restoreId) && interaction.highlightSelectedNode(restoreId);
        interaction.setHighlightEdge();
        state.isRenderComplete.value = renderComplete;
        // 获取用户拖动设置后的zoom缩放级别
        const zoom = localStorage.getItem('failure-topo-zoom');
        if (zoom) {
          // localStorage 取出为 string，缩放接口要求 number
          interaction.handleZoomChange(Number(zoom));
          state.zoomValue.value = Number(zoom);
        }
        // biome-ignore lint/complexity/noForEach: preserve existing graph item iteration
        renderData.nodes.forEach(node => {
          if (node.is_deleted) {
            const deleteNode = graph.findById(node.id) as INode;
            if (!deleteNode) return;
            // biome-ignore lint/complexity/noForEach: preserve existing graph item iteration
            deleteNode.getEdges().forEach(edge => {
              edge.hide();
            });
            deleteNode.hide();
          }
        });
        /** 节点删除态处理完后同步嵌套及顶层 combo 显隐，避免留下空层级框 */
        timeline.applyNestedComboVisibility();
        timeline.applyRootComboVisibility();
        /** 重绘后按当前时间轴帧恢复节点、边和 Combo 显隐；init=true 避免位置未变化时提前返回 */
        timeline.handleTimelineChange(state.timelinePosition.value, true, true);
        topoData.moveToCenterIfNeeded(
          graph,
          state.resourceNodeId.value,
          state.graphRef.value!.clientWidth,
          state.graphRef.value!.clientHeight
        );
        interaction.toFrontAnomalyEdge();
        /** 动画结束后再同步一次图层，避免延迟重绘改变节点和边的顺序。 */
        if (toFrontEdgeTimer !== null) clearTimeout(toFrontEdgeTimer);
        toFrontEdgeTimer = setTimeout(() => {
          if (myVersion !== renderVersion) return;
          interaction.toFrontAnomalyEdge();
        }, 500);
      })
      .catch(() => {
        if (myVersion !== renderVersion) return;
        state.errorData.value = { isError: true, isNoData: false, msg: t('图谱布局失败，请刷新重试') };
      });
  };

  // ---------------------------------------------------------------------------
  // 窗口 resize 处理
  // ---------------------------------------------------------------------------

  /** 窗口变化 */
  function handleResize() {
    const graph = getGraph();
    if (!graph || graph.get('destroyed') || !state.graphRef.value) return;
    /** 播放过程中不需 resize，等待播放完毕后判断 resize */
    if (state.isPlay.value) {
      state.cacheResize.value = true;
      return;
    }
    const graphWidth = graph.getWidth();
    const { height } = document.querySelector('.failure-topo')!.getBoundingClientRect();
    const { width } = state.graphRef.value.getBoundingClientRect();
    if (width <= 0 || height <= 40) return;
    state.cacheResize.value = false;
    state.tooltipCompRef.value?.hide?.();
    tooltip.hideG6Tooltip();
    graph.changeSize(width, height - 40);
    graph.get('viewController').changeSize(width, height - 40);
    // G6 layout() 不会重新执行容器投影。宽度变化时复用完整图和当前帧，不重取接口。
    if (!manuallyPositioned && Math.round(graphWidth) !== Math.round(width) && graph.getNodes().length) {
      return renderGraph(topoData.topoRawDataCache.value.complete, state.isRenderComplete.value);
    }
    // 仅扩展外框，修改中心会让 G6 一并平移后代，拖离已有路径。
    for (const combo of graph.getCombos()) {
      const model = combo.getModel() as ITopoCombo;
      if (model.parentId || width <= model.width) continue;
      graph.updateItem(combo, { width, size: [width, model.height], fixSize: [width, model.height] });
    }
    graph.layout();
    /** resize + layout 完成后，触发缓存的回调（如 handleResetPlay 延迟启动播放）
     *  G6 v3 中 graph.layout() 只触发 afterlayout 事件，不触发 afterrender，
     *  而 resizeCacheCallback 仅在 initGraph 的 afterrender 中被调用，
     *  导致侧滑关闭时 resizeCacheCallback 永远不会被执行。
     *  在此处显式调用，确保 resize 完成后回调能触发。
     *  回调内部会先清空自身，afterrender 的重复调用不会造成问题。 */
    state.resizeCacheCallback.value?.();
    graph.translate(graphWidth - width > 450 ? -10 : 0, 0);
    const zoom = localStorage.getItem('failure-topo-zoom');
    if (zoom) {
      // localStorage 取出为 string，缩放接口要求 number
      interaction.handleZoomChange(Number(zoom));
      state.zoomValue.value = Number(zoom);
    }
    timeline.handleTimelineChange(state.timelinePosition.value, true, true);
    /** 打开时会触发导致动画消失 */
    const highlightedNode = graph.findAllByState('node', 'highlight')[0];
    if (highlightedNode) {
      interaction.highlightSelectedNode(highlightedNode);
    } else if (state.resourceNodeId.value) {
      const isNavSelectNode = interaction.navSelectNode.value.some(node => node.id === state.resourceNodeId.value);
      if (isNavSelectNode) {
        const navNodeId = interaction.navSelectNode.value[0]?.id;
        navNodeId && interaction.highlightSelectedNode(navNodeId);
        return;
      }
      interaction.highlightSelectedNode(state.resourceNodeId.value);
    }
    if (!state.resourceEdgeId.value) {
      // biome-ignore lint/complexity/noForEach: preserve existing graph item iteration
      graph.getEdges().forEach(edge => {
        edge && graph.setItemState(edge, 'highlight', false);
      });
    }
  }

  const onResize = debounce(300, handleResize);
  watch(state.isPlay, playing => {
    if (!playing && state.cacheResize.value) onResize();
  });

  // ---------------------------------------------------------------------------
  // Graph 初始化
  // ---------------------------------------------------------------------------

  /** 初始化图表相关 */
  const initGraph = async () => {
    if (!topoData.topoRawData.value) return;
    const { width, height } = state.graphRef.value!.getBoundingClientRect();
    const maxHeight = Math.max(160 * TopoLayout.getRootCombos(topoData.topoRawData.value).length, height);

    // 注册自定义 G6 类型（需要在 Graph 创建之前注册 edge、combo、behavior）
    registerAllBeforeGraph({
      getCanvasByPoint: interaction.getCanvasByPoint,
    });
    tooltip.registerCustomTooltip();

    // 创建 Graph 实例，赋值到 shallowRef
    const graph = new Graph({
      container: state.graphRef.value as HTMLElement,
      width,
      height: maxHeight,
      fitViewPadding: 40,
      fitCenter: false,
      fitView: false,
      minZoom: interaction.MIN_ZOOM,
      maxZoom: 2,
      groupByTypes: false,
      plugins: [state.g6TooltipRef.value],
      defaultNode: {
        type: 'circle',
        size: 40,
        style: {
          cursor: 'pointer',
        },
        // 定义连接点
        anchorPoints: [
          [0.5, 0], // 顶部中间
          [0, 0.5], // 左侧中间
          [1, 0.5], // 右侧中间
          [0.5, 1], // 底部中间
        ],
      },
      defaultEdge: {
        size: 1,
        color: '#63656D',
        style: {
          cursor: 'pointer',
        },
      },
      modes: {
        default: [
          'drag-node-with-fixed-combo',
          'drag-canvas-no-move',
          'drag-canvas-move',
          {
            type: 'scroll-canvas',
            scalableRange: -0.92,
          },
        ],
      },
      comboStateStyles: {
        active: {
          fill: '#3A3B3D',
          stroke: '#3A3B3D',
        },
        inactive: {
          fill: '#3A3B3D',
          stroke: '#3A3B3D',
        },
      },
    });
    state.graphInstanceRef.value = graph;

    // 创建文本截断函数（基于 graph canvas context），注册自定义节点
    const truncateByTextWidth = createTruncateByTextWidth(graph.get('canvas').get('context'));
    registerAllAfterGraph(truncateByTextWidth);
    graph.node(node => {
      return {
        ...node,
        stateStyles: {
          active: {
            stroke: '#3A3B3D',
          },
        },
        type: 'topo-node',
      };
    });
    graph.edge((cfg: any) => {
      const { is_anomaly, anomaly_score, source, target } = cfg;
      const isDirected = isDirectedEdge(cfg);
      const color = is_anomaly ? '#F55555' : '#63656E';
      const isSelfLoop = source === target;

      const edg = {
        ...cfg,
        type: 'topo-edge',
        style: {
          cursor: 'pointer',
          lineAppendWidth: 15,
          endArrow: isDirected
            ? {
                path: Arrow.triangle(10, 10, 0),
                d: 0,
                fill: color,
                stroke: color,
                lineDash: [0, 0],
              }
            : false,
          stroke: color,
          lineWidth: is_anomaly ? (anomaly_score > 0 ? 3 : 1.5) : 1,
          lineDash: is_anomaly ? [4, 2] : false,
        },
      };
      if (isSelfLoop) {
        return {
          ...edg,
          shape: 'loop',
          type: 'topo-edge-loop',
          loopCfg: {
            dist: 60, // 自环边与节点的距离
            clockwise: true, // 顺时针方向
          },
        };
      }
      return edg;
    });
    graph.combo((cfg: any) => {
      const originLabel = cfg.originLabel || cfg.label;
      const model = {
        ...cfg,
        originLabel: originLabel,
      };
      if (cfg.parentId) {
        // label宽度为cfg.width减去"反馈根因节点"文本宽度
        const labelWidth = cfg.width - (cfg.is_feedback_root ? 90 : 56);
        const link = canJumpByType(cfg);
        const fill = link ? '#699DF4' : '#C4C6CC';
        return {
          ...model,
          type: 'service-combo',
          label: truncateByTextWidth(cfg.label, labelWidth),
          style: {
            fill: cfg.style?.fill ?? '#34383d',
            stroke: '#7A7C80',
            lineWidth: 1,
            lineDash: [2, 3],
            opacity: 1,
            radius: 4,
          },
          labelCfg: {
            style: {
              fill,
              opacity: 1,
              cursor: link ? 'pointer' : 'default',
            },
            // 启用 label 事件捕获
            triggerable: true,
          },
        };
      }
      return model;
    });
    renderGraph();

    // ---------------------------------------------------------------------------
    // 事件绑定
    // ---------------------------------------------------------------------------

    /** 点击tips时，关闭右侧资源打开的tips */
    graph.on('tooltipchange', tooltip.handleTooltipChange);

    /** 点击非节点、非边，清除高亮状态 */
    graph.on('click', e => {
      if (!e.item || (e.item.getType() !== 'node' && e.item.getType() !== 'edge')) {
        interaction.clearAllStats();
      }
      if (e.item?.getType?.() !== 'node') tooltip.dismissPinnedNodeTip();
      setTimeout(interaction.toFrontAnomalyEdge, 500);
    });

    // 初始化 DOM tooltip 元素并绑定 combo/node tooltip 事件
    tooltip.initComboLabelTooltip();
    tooltip.initNodeInfoTooltip();
    const whenNotDragging = (handler: (event: IG6GraphEvent) => void) => (event: IG6GraphEvent) => {
      if (!activeNodeDrags.has(graph)) handler(event);
    };
    graph.on('combo:mouseenter', whenNotDragging(tooltip.handleComboMouseEnter));
    graph.on('combo:mouseleave', whenNotDragging(tooltip.handleComboMouseLeave));
    graph.on('node:mouseenter', whenNotDragging(tooltip.handleNodeMouseEnter));
    graph.on('node:mouseleave', whenNotDragging(tooltip.handleNodeMouseLeave));
    graph.on('node:click', tooltip.handleNodeClick);
    const hideDragTips = () => {
      tooltip.hideComboLabelTooltip();
      tooltip.hideNodeDetailTip();
    };
    graph.on('node:dragstart', hideDragTips);
    graph.on('combo:dragstart', hideDragTips);
    graph.on('topo:positions-changed', timeline.handlePositionsChanged);

    /** 监听手势缩放联动缩放轴数据 */
    graph.on('viewportchange', ({ action }) => {
      if (action === 'zoom') {
        state.zoomValue.value = graph.getZoom() * 10;
      }
      syncRootLabels(graph);
    });
    graph.on('afterupdateitem', ({ item }) => {
      if (item.getType() === 'combo' && !item.getModel().parentId) syncRootLabels(graph, [item as ICombo]);
    });
    // 手工调整后的布局只改变视口尺寸，直至数据重绘。
    const markPositioned = () => {
      manuallyPositioned = true;
    };
    graph.on('node:drag', markPositioned);
    graph.on('combo:drag', markPositioned);
    graph.on('afterrender', () => {
      manuallyPositioned = false;
      syncRootLabels(graph);
      state.resizeCacheCallback.value?.();
    });
    /** 设置节点高亮状态 */
    graph.on('node:click', event => {
      interaction.highlightSelectedNode(event.item);
    });
    /** 设置边高亮状态 */
    graph.on('edge:click', ({ item }) => {
      graph.setAutoPaint(false);
      const model = item.getModel();
      const { count } = model;
      interaction.clearEdgeState(item, count === 1);
      graph.paint();
      graph.setAutoPaint(true);
      state.resourceEdgeId.value = topologyEdgeId(model);
      if (count === 1) {
        graph.setItemState(item, 'highlight', true);
        graph.setItemState(item, 'dark', true);
      }
    });

    graph.on('combo:click', e => {
      state.tooltipCompRef.value?.hide?.();
      tooltip.hideG6Tooltip();
      tooltip.hideComboLabelTooltip();

      // 点击"反馈新根因"，打开反馈弹窗
      const { target, item } = e;
      const model = item.getModel();
      if (model.type !== 'service-combo') return;
      if (target.get('name') === 'text-shape') {
        handleToLink(model, state.bkzIds.value, state.incidentDetailData.value);
        return;
      }
      if (target.get('className') === 'sub-combo-label-feedback') {
        // getModel() 返回 G6 配置，反馈根因按业务节点模型使用
        interaction.handleFeedBack(model as ITopoNode);
      }
    });
    /** 触发下一帧播放 - 动画完成后继续处理队列 */
    graph.on('afteritemstatechange', ({ state }) => {
      if (state && !(state as string).includes('show-animate')) return;
      timeline.onAnimationStateChange();
    });
    nextTick(() => {
      addListener(state.graphRef.value as HTMLElement, onResize);
    });
  };

  // ---------------------------------------------------------------------------
  // G6 资源清理（由主文件在 onUnmounted 中调用）
  // ---------------------------------------------------------------------------

  /** 清理 G6 资源（动画、resize 监听、Graph 实例），由主文件在 onUnmounted 中调用 */
  const cleanupGraph = () => {
    /** 版本号自增，使在飞的 renderGraph Promise 完成后不再写入画布，避免卸载后访问已销毁 Graph */
    renderVersion++;
    /** 清理 toFrontAnomalyEdge 延迟回调，避免卸载后触发 */
    if (toFrontEdgeTimer !== null) clearTimeout(toFrontEdgeTimer);
    toFrontEdgeTimer = null;
    const graphEl = state.graphRef.value;
    graphEl && removeListener(graphEl as HTMLElement, onResize);
    const graph = getGraph();
    if (graph) activeNodeDrags.get(graph)?.();
    clearAllG6Animations(graph);
    if (graph && !graph.get('destroyed')) {
      graph.destroy();
    }
    // 置空 shallowRef，释放 G6 实例和 Tooltip 插件的引用，允许 GC 回收
    state.graphInstanceRef.value = undefined;
    state.g6TooltipRef.value = undefined;
  };

  return {
    initGraph,
    renderGraph,
    handleResize,
    cleanupGraph,
  };
}

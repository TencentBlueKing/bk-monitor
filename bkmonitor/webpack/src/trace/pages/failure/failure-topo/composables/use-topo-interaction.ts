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

/**
 * @file 拓扑图交互处理 Composable
 * @description 负责管理 FailureTopo 组件的所有交互 handler
 *
 * ## 职责
 * - 节点/边概览交互（handleViewService*, handleViewResource）
 * - 边高亮交互（handleHighlightEdge, setHighlightEdge, clearEdgeState, toFrontAnomalyEdge, clearAllStats）
 * - 反馈根因交互（handleFeedBack, handleFeedBackChange, feedbackIncidentRootApi）
 * - 缩放交互（handleZoomChange, handleResetZoom, handleUpdateZoom）
 * - UI 控制交互（handleCollapseChange, handleShowLegend, handleHideTooltips）
 * - 详情跳转交互（handleToDetailSlider, handleToDetailTab, handleRootToSpan, goToTracePage）
 * - 聚合配置交互（handleUpdateAggregateConfig）
 * - 导航计算属性（navSelectNode）
 * - 辅助函数（handleNodeInfoTooltip, getCanvasByPoint）
 *
 * ## 依赖注入
 * - state: 从 useTopoState 接收响应式状态
 * - data: 从 useTopoData 接收数据和函数
 * - graphAccess / tooltipAccess / renderGraphAccess: 见 types/composable.ts
 * - emit: Vue 组件 emit 函数
 */

import { type Ref, computed } from 'vue';

import { Message } from 'bkui-vue';
import { cloneDeep } from 'lodash';
import { feedbackIncidentRoot } from 'monitor-api/modules/incident';
import { copyText } from 'monitor-common/utils/utils';

import { checkIsRoot } from '../../utils';
import { getComboCanvasBounds } from '../graph/get-canvas-by-point';
import {
  currentFrameRootCauseSource,
  escapeTooltipText,
  resolveRootCauseDisplay,
  rootCauseTypeI18nKey,
  topologyEdgeId,
} from '../snapshot-analysis';
import { canJumpByType, handleToLink, typeToLinkHandle } from '../utils';

import type { GraphAccess, RenderGraphAccess, TooltipAccess, TopoEmitFn } from '../types/composable';
import type { DetailType, NavSelectNodeItem, TooltipType, TopoRawDataCache } from '../types/g6';
import type { IEdge, IEntity, IncidentDetailData, ITopoData, ITopoNode } from '../types/topo';
import type { ResourceGraphExpose, TooltipCompExpose } from './use-topo-state';
import type { Graph, ICombo, Item } from '@antv/g6';

// ============================================================================
// 类型定义
// ============================================================================

/** useTopoInteraction 需要从 useTopoData 接收的数据子集 */
export interface TopoInteractionData {
  aggregateCall: Ref<boolean>;
  aggregateConfig: Ref<Record<string, any>>;
  aggregateVersion: Ref<boolean>;
  autoAggregate: Ref<boolean>;
  topoRawData: Ref<ITopoData | null>;
  topoRawDataCache: Ref<TopoRawDataCache>;
  filterEdges: (edges: IEdge[], nodes: ITopoNode[], nodeId: string) => IEdge[];
  findEdges: (edges: IEdge[], target: IEdge) => IEdge | undefined;
  getGraphData: (isAutoRefresh?: boolean) => Promise<void>;
  handleChangeRefleshTime: (time: number) => void;
  moveToCenterIfNeeded: (graph: Graph, itemId: string, containerWidth: number, containerHeight: number) => void;
}

/** useTopoInteraction 需要从 useTopoState 接收的状态子集 */
export interface TopoInteractionState {
  bkzIds: Ref<string[]>;
  curLinkedEdges: Ref<IEdge[]>;
  // Misc state
  detailInfo: Ref<ITopoNode | Record<string, unknown>>;
  detailType: Ref<DetailType>;
  edgeDetail: Ref<IEdge>;
  // Feedback state
  feedbackCauseShow: Ref<boolean>;
  feedbackModel: Ref<{ entity: IEntity }>;
  graphRef: Ref<HTMLElement | null>;
  incidentDetailData: Ref<IncidentDetailData>;
  isClickEdgeItem: Ref<boolean>;
  isPlay: Ref<boolean>;
  nodeDetail: Ref<ITopoNode>;
  // Node selection state
  nodeEntityId: Ref<string>;
  nodeEntityName: Ref<string>;
  resizeCacheCallback: Ref<(() => void) | null>;
  resourceEdgeId: Ref<string>;
  resourceGraphRef: Ref<ResourceGraphExpose>;
  resourceNodeId: Ref<string>;
  selectNode: Ref<ReadonlyArray<number | string>>;
  showLegend: Ref<boolean>;
  showResourceGraph: Ref<boolean>;
  showServiceOverview: Ref<boolean>;
  showViewResource: Ref<boolean>;
  timelinePosition: Ref<number>;
  // DOM refs
  tooltipCompRef: Ref<TooltipCompExpose>;
  tooltipsEdge: Ref<IEdge>;
  // Tooltip state
  tooltipsModel: Ref<ITopoNode | ITopoNode[]>;
  tooltipsType: Ref<TooltipType>;
  // UI control
  zoomValue: Ref<number>;
  // Hooks
  t: (...args: any[]) => string;
  updateAlarmDetailData: (params: { bk_biz_id?: number; id?: string }) => void;
}

// ============================================================================
// Constants
// ============================================================================

/** G6 Graph.minZoom 下限（真实缩放比，如 0.2 表示 20%）；勿与 zoomValue（值/10）混用 */
export const MIN_ZOOM = 0.2;

// ============================================================================
// Composable
// ============================================================================

export function useTopoInteraction(
  state: TopoInteractionState,
  topoData: TopoInteractionData,
  graphAccess: GraphAccess,
  tooltipAccess: TooltipAccess,
  renderGraphAccess: RenderGraphAccess,
  emit: TopoEmitFn
) {
  const graph = () => graphAccess.getGraph();
  const g6Tooltip = () => tooltipAccess.getTooltip();

  // ---------------------------------------------------------------------------
  // 导航计算属性
  // ---------------------------------------------------------------------------

  /** 根据左侧选中节点组计算出画布高亮节点信息 */
  const navSelectNode = computed((): NavSelectNodeItem[] => {
    // Vue Array prop 可能含 number，统一转 string 再与节点 id 比较
    const val = [...state.selectNode.value].map(String);
    const rootNode: NavSelectNodeItem[] = [];
    if (!val.length) return rootNode;
    topoData.topoRawData.value?.nodes?.forEach?.(node => {
      if (val.includes(node.id)) {
        rootNode.push({ id: node.id, entityId: node.entity.entity_id, entity_name: node.entity.entity_name });
      } else if (node.aggregated_nodes.length) {
        node.aggregated_nodes.forEach(aggNode => {
          val.includes(aggNode.id) &&
            rootNode.push({
              id: node.id,
              entityId: aggNode.entity.entity_id,
              entity_name: aggNode.entity.entity_name,
            });
        });
      }
    });
    return rootNode;
  });

  // ---------------------------------------------------------------------------
  // 辅助函数（供 initGraph / renderGraph 使用）
  // ---------------------------------------------------------------------------

  /** 获取 combo 在画布坐标系下的包围盒边界（包装 getComboCanvasBounds） */
  const getCanvasByPoint = (combo: ICombo) => getComboCanvasBounds(combo, graph()!);

  /** 容器 < 普通边 < 高亮边 < 节点和文字底色。动画只更新虚线，不再改层级。 */
  const toFrontAnomalyEdge = (selected?: Item) => {
    const g = graph();
    const edges = g.getEdges();
    for (const edge of edges) edge.toFront();
    for (const edge of edges) {
      if (edge.hasState('highlight')) edge.toFront();
    }
    selected?.toFront();
    for (const node of g.getNodes()) node.toFront();
  };

  /** 清除边状态 */
  const clearEdgeState = (item: Item, highlight = true) => {
    const g = graph();
    g.getEdges().forEach(edge => {
      g.clearItemStates(edge, ['dark', highlight && 'highlight']);
    });
    g.setItemState(item, 'dark', true);
    toFrontAnomalyEdge(item);
  };

  /** 清除高亮状态（供 initGraph click 事件使用） */
  const clearAllStats = () => {
    const g = graph();
    g.setAutoPaint(false);
    // biome-ignore lint/complexity/noForEach: <explanation>
    g.getEdges().forEach(edge => {
      if (topologyEdgeId(edge.getModel()) === state.resourceEdgeId.value) {
        edge.toFront();
        return;
      }
      g.clearItemStates(edge, ['dark', 'highlight']);
      // graph.setItemState(edge, 'dark', true);
      edge.toFront();
    });
    // biome-ignore lint/complexity/noForEach: <explanation>
    g.getNodes().forEach(node => {
      g.clearItemStates(node, ['dark', 'highlight', 'running']);
      node.toFront();
    });
    g.paint();
    g.setAutoPaint(true);
  };

  /** 同一时刻只保留一个节点的选中高亮，样式与画布手动点击一致 */
  const highlightSelectedNode = (itemOrId?: Item | string) => {
    const g = graph();
    if (!g || g.get('destroyed')) return;
    const item = typeof itemOrId === 'string' ? g.findById(itemOrId) : itemOrId;
    if (itemOrId && !item) return;
    g.setAutoPaint(false);
    // biome-ignore lint/complexity/noForEach: preserve existing graph item iteration
    g.getEdges().forEach(edge => {
      if (item && (edge.getSource() === item || edge.getTarget() === item)) {
        g.setItemState(edge, 'dark', true);
        edge.toFront();
      } else {
        g.setItemState(edge, 'dark', false);
      }
    });
    // biome-ignore lint/complexity/noForEach: preserve existing graph item iteration
    g.getNodes().forEach(node => {
      g.clearItemStates(node, ['dark', 'highlight', 'running']);
      g.setItemState(node, 'dark', true);
      node.toFront();
    });
    if (item?.getType() === 'node') {
      g.setItemState(item, 'dark', false);
      g.setItemState(item, 'highlight', true);
    }
    g.paint();
    g.setAutoPaint(true);
  };

  // ---------------------------------------------------------------------------
  // 节点详情 info tooltip
  // ---------------------------------------------------------------------------

  /** 处理节点详情 info tooltip 内部结构 */
  const handleNodeInfoTooltip = (model: ITopoNode) => {
    const isShowRootText = model.is_feedback_root || checkIsRoot(model?.entity);
    const isAggregatedNode = model.aggregated_nodes.length > 0;
    const nodeDetailTips: { label: string; value: string; variant?: 'root-reason' }[] = [];

    // 节点名称
    if (!isAggregatedNode) {
      nodeDetailTips.push({ label: state.t('名称'), value: model.entity.entity_name });
    }
    // 节点告警信息
    if (model.alert_display?.alert_name) {
      nodeDetailTips.push({
        label: state.t('包含告警'),
        value: `${model.alert_display?.alert_name} ${
          model.alert_display?.alert_name && model.alert_ids?.length > 1
            ? state.t('等共 {0} 个同类告警', [model.alert_ids.length])
            : ''
        } `,
      });
    }
    // 节点其他信息组
    const res = [
      { label: state.t('分类'), value: model.entity.rank.rank_category.category_alias },
      { label: state.t('节点类型'), value: model.entity.properties?.entity_category || model.entity.rank_name },
      { label: state.t('所属业务'), value: `[#${model.bk_biz_id}] ${model.bk_biz_name}` },
    ];
    nodeDetailTips.push(...res);
    // 节点服务信息
    if (model.entity?.tags?.BcsService) {
      nodeDetailTips.push({ label: state.t('所属服务'), value: model.entity?.tags?.BcsService?.name });
    }
    const rootCauseFrame = currentFrameRootCauseSource(topoData.topoRawDataCache.value, state.timelinePosition.value);
    const rootCause = resolveRootCauseDisplay(model, rootCauseFrame.analysis, rootCauseFrame.nodes);
    const rootCauseTypeKey = rootCauseTypeI18nKey(rootCause.type);
    if (isShowRootText && (rootCauseTypeKey || rootCause.summary)) {
      nodeDetailTips.push({
        label: rootCauseTypeKey ? state.t(rootCauseTypeKey) : '',
        value: rootCause.summary,
        variant: 'root-reason',
      });
    }

    // 聚合节点标题
    let aggregateTitleHtml = '';
    if (isAggregatedNode) {
      const { total_count, anomaly_count, entity } = model;
      const entityShowType = entity.properties.entity_show_type;
      const hasAnomaly = (anomaly_count as number) > 0;
      const titleText = hasAnomaly
        ? state.t('共 {0} 个 {1} 节点，其中 {2} 个异常', [
            `<span class="info-aggregate-title__weight">${total_count}</span>`,
            entityShowType,
            `<span class="info-aggregate-title__error-color">${anomaly_count}</span>`,
          ])
        : state.t('共 {0} 个 {1} 节点', [
            `<span class="info-aggregate-title__weight">${total_count}</span>`,
            entityShowType,
          ]);
      aggregateTitleHtml = `<div class='info-aggregate-title'>${titleText}</div>`;
    }

    const itemsHtml = nodeDetailTips
      .map(item => {
        if (item.variant === 'root-reason') {
          const tagHtml = item.label ? `<span class='item-reason-tag'>${escapeTooltipText(item.label)}</span>` : '';
          return `<div class='node-detail-tips_item node-detail-tips_item--reason'>
              <span class='item-label'>${tagHtml}</span>
              <span class='item-value'>${escapeTooltipText(item.value)}</span>
            </div>`;
        }
        return `<div class='node-detail-tips_item'>
              <span class='item-label'>${item.label}：</span>
              <span class='item-value'>${item.value}</span>
            </div>`;
      })
      .join('');

    return `<div class='node-detail-tips_body'>${aggregateTitleHtml}${itemsHtml}</div>${
      isAggregatedNode ? '' : buildNodeTipActions(model)
    }`;
  };

  /** 悬浮层底部操作，和设计稿的三个入口一致 */
  const buildNodeTipActions = (model: ITopoNode) => {
    const actions = [
      `<button type='button' class='node-detail-tips_action' data-tip-action='overview'>
        <i class='icon-monitor icon-mc-overview'></i><span>${state.t('节点概览')}</span>
      </button>`,
    ];
    if (canJumpByType(model)) {
      const title = typeToLinkHandle[model?.entity?.entity_type]?.title ?? state.t('服务详情页');
      const jumpText = state.t('前往 <{0}> 查看', [title]);
      const jumpLabel = jumpText.includes('{0}') ? jumpText.replace('{0}', title) : jumpText;
      actions.push(
        `<button type='button' class='node-detail-tips_action' data-tip-action='link'>
          <i class='icon-monitor icon-fenxiang'></i><span>${jumpLabel}</span>
        </button>`
      );
    }
    actions.push(
      `<button type='button' class='node-detail-tips_action' data-tip-action='copy'>
        <i class='icon-monitor icon-mc-copy'></i><span>${state.t('复制节点名')}</span>
      </button>`
    );
    return `<div class='node-detail-tips_actions'>${actions.join("<i class='node-detail-tips_divider'></i>")}</div>`;
  };

  /** 悬浮层底部操作：概览、跳转、复制 */
  const handleNodeTipAction = (model: ITopoNode, action: string) => {
    if (action === 'overview') {
      handleViewServiceFromTopo({
        type: 'node',
        data: model,
        sourceNode: model,
        isAggregatedEdge: false,
      });
      return;
    }
    if (action === 'link') {
      handleToLink(model, state.bkzIds.value, state.incidentDetailData.value);
      return;
    }
    if (action === 'copy') {
      copyText(model?.entity?.entity_name || '');
      Message({
        theme: 'success',
        message: state.t('复制成功'),
      });
    }
  };

  // ---------------------------------------------------------------------------
  // 边高亮交互
  // ---------------------------------------------------------------------------

  /** 切换 node 清除高亮边信息 */
  const setHighlightEdge = (highlight = true, nodeId = '') => {
    const g = graph();
    if (state.resourceEdgeId.value) {
      const edge = g.getEdges().find(edge => {
        return topologyEdgeId(edge.getModel()) === state.resourceEdgeId.value;
      });
      highlight && edge && g.setItemState(edge, 'highlight', true);
      if (!highlight && edge) {
        const { source, target } = edge.getModel();
        const statesToClear = nodeId && [source, target].includes(nodeId) ? ['highlight'] : ['highlight', 'dark'];
        g.clearItemStates(edge, statesToClear);
      }
    }
    if (!highlight) state.resourceEdgeId.value = '';
  };

  /** 点击节点概览中的关联边，画布中对应的边高亮 */
  const handleHighlightEdge = (edge: IEdge) => {
    const g = graph();
    // 对于聚合边，每个边上会携带当前最外层作为容器变的属性，聚合边需要高亮的是容器边
    const isAggregated = edge?.properties?.aggregated_by?.length > 0;
    const sourceId = isAggregated ? edge.properties.aggregated_by[0] : edge.source;
    const targetId = isAggregated ? edge.properties.aggregated_by[1] : edge.target;
    const legacyContainer =
      isAggregated &&
      !edge.properties?.aggregated_by_id &&
      g.getEdges().find(item => {
        const model = item.getModel();
        return model.source === sourceId && model.target === targetId && model.edge_type === edge.edge_type;
      });
    state.resourceEdgeId.value =
      edge.properties?.aggregated_by_id || topologyEdgeId(legacyContainer ? legacyContainer.getModel() : edge);
    g.setAutoPaint(false);
    // biome-ignore lint/complexity/noForEach: <explanation>
    g.getNodes().forEach(function (node) {
      g.clearItemStates(node, ['dark', 'highlight']);
      g.setItemState(node, 'highlight', true);
    });
    // biome-ignore lint/complexity/noForEach: <explanation>
    g.getEdges().forEach(curEdge => {
      g.clearItemStates(curEdge, ['dark', 'highlight']);
      g.setItemState(curEdge, 'dark', true);
      if (topologyEdgeId(curEdge.getModel()) === state.resourceEdgeId.value) {
        g.setItemState(curEdge, 'dark', false);
        g.setItemState(curEdge, 'highlight', true);
      }
    });
    toFrontAnomalyEdge();
    g.paint();
    g.setAutoPaint(true);
  };

  // ---------------------------------------------------------------------------
  // 服务概览 / 资源拓扑交互
  // ---------------------------------------------------------------------------

  /** 通过主画布的 tooltip 打开节点/边概览 */
  const handleViewServiceFromTopo = ({
    type,
    data: tooltipData,
    sourceNode,
    isAggregatedEdge,
  }: {
    data: IEdge | ITopoNode;
    isAggregatedEdge: boolean;
    sourceNode: ITopoNode | ITopoNode[] | null;
    type: DetailType;
  }) => {
    const g = graph();
    const t = g6Tooltip();
    if (type === 'node') {
      const nodeData = tooltipData as ITopoNode;
      const srcNode = sourceNode as ITopoNode;
      setHighlightEdge(false, srcNode.id);
      if (
        state.showServiceOverview.value ||
        (state.resourceNodeId.value && state.resourceNodeId.value !== srcNode.id)
      ) {
        highlightSelectedNode(srcNode.id);
      }
      if (!state.showServiceOverview.value) {
        state.showServiceOverview.value = true;
      }

      state.nodeDetail.value = nodeData;
      const { edges = [], nodes = [] } = topoData.topoRawDataCache.value.complete;
      state.curLinkedEdges.value = topoData.filterEdges(edges, nodes, nodeData.id);

      // 保存当前选中节点的ID
      state.resourceNodeId.value = srcNode.id;
      // 部分来源节点会把实体挂在 model 上
      const nodeWithModel = nodeData as ITopoNode & { model?: { entity?: IEntity } };
      state.nodeEntityId.value = nodeData?.entity?.entity_id || nodeWithModel?.model?.entity?.entity_id;
      emit('changeSelectNode', srcNode.id);
    } else {
      if (!state.showServiceOverview.value) {
        state.showServiceOverview.value = true;
      }
      state.edgeDetail.value = tooltipData as IEdge;
      state.isClickEdgeItem.value = true;
      // 处理聚合边，聚合边只有明确选中才高亮
      if (isAggregatedEdge) {
        const edges = g.getEdges();
        const srcNodes = sourceNode as ITopoNode[];
        // 遍历每个边，查找匹配的属性
        const edge = edges.find(edge => {
          const model = edge.getModel();
          const selected = tooltipData as IEdge;
          if (selected.properties?.aggregated_by_id) {
            return topologyEdgeId(model) === selected.properties.aggregated_by_id;
          }
          return (
            model.source === srcNodes?.[0]?.entity?.entity_id &&
            model.target === srcNodes?.[1]?.entity?.entity_id &&
            model.edge_type === selected.edge_type
          );
        });
        if (edge && !edge.hasState('highlight')) {
          clearEdgeState(edge);
          g.setItemState(edge, 'highlight', true);
          g.setItemState(edge, 'dark', true);
        }
      }
    }
    // 当前节点/边的类型
    state.detailType.value = type;
    state.tooltipCompRef.value?.hide?.();
    t?.hide?.();
  };

  /** 通过资源拓扑的 tooltip 打开节点/边概览 */
  const handleViewServiceFromResource = ({ type, data: tooltipData }: { data: ITopoNode; type: DetailType }) => {
    if (type === 'node') {
      if (!state.showServiceOverview.value) {
        state.showServiceOverview.value = true;
      }
      state.nodeDetail.value = tooltipData;
      const { edges = [], nodes = [] } = topoData.topoRawDataCache.value.complete;
      state.curLinkedEdges.value = topoData.filterEdges(edges, nodes, tooltipData.id);
      state.detailType.value = 'node';
      state.showViewResource.value = false;
    }
  };

  /** 通过顶部开关打开节点/边概览，展示当前选中节点的概览 */
  const handleViewServiceFromTop = () => {
    const g = graph();
    // biome-ignore lint/complexity/noForEach: <explanation>
    g.getNodes().forEach(node => {
      const model = node.getModel() as ITopoNode;
      if ((model.entity as { entity_id: string })?.entity_id === state.nodeEntityId.value) {
        state.nodeDetail.value = model;
        state.detailType.value = 'node';
        const { edges = [], nodes = [] } = topoData.topoRawDataCache.value.complete;
        state.curLinkedEdges.value = topoData.filterEdges(edges, nodes, model.id as string);
      }
    });
  };

  /** 打开资源拓扑 */
  const handleViewResource = ({
    sourceNode,
    node,
  }: {
    /** 资源图节点可能带 model 包装 */
    node: ITopoNode & { model?: { entity?: IEntity } };
    sourceNode: ITopoNode;
  }) => {
    const t = g6Tooltip();
    if (state.showResourceGraph.value || (state.resourceNodeId.value && state.resourceNodeId.value !== sourceNode.id)) {
      highlightSelectedNode(sourceNode.id);
    }
    if (!state.showResourceGraph.value) {
      state.showResourceGraph.value = true;
    }
    // 保存当前选中节点的ID
    state.resourceNodeId.value = sourceNode.id;
    state.nodeEntityId.value = node?.entity?.entity_id || node?.model?.entity?.entity_id;
    state.nodeEntityName.value = node?.entity?.entity_name || node?.model?.entity?.entity_name;
    state.nodeDetail.value = sourceNode;
    t.hide();
    emit('changeSelectNode', sourceNode.id);
  };

  // ---------------------------------------------------------------------------
  // 反馈根因交互
  // ---------------------------------------------------------------------------

  /** 反馈根因 API 调用 */
  const feedbackIncidentRootApi = (isCancel = false) => {
    const { id, incident_id, bk_biz_id } = state.incidentDetailData.value;
    const params = {
      id,
      incident_id,
      bk_biz_id,
      feedback: {
        incident_root: state.feedbackModel.value.entity.entity_id,
        content: '',
      },
    };
    if (isCancel) {
      (params as any).is_cancel = true;
    }
    feedbackIncidentRoot(params).then(async () => {
      Message({
        theme: 'success',
        message: state.t('取消反馈成功'),
      });
      await topoData.getGraphData();
      renderGraphAccess.renderGraphCallback();

      // 刷新节点概览数据
      setTimeout(() => {
        handleViewServiceFromTop();
      }, 500);
    });
  };

  /** 反馈新根因，反馈后需要重新调用接口拉取数据 */
  const handleFeedBack = (model: ITopoNode) => {
    const t = g6Tooltip();
    state.tooltipCompRef.value?.hide?.();
    t?.hide?.();
    state.feedbackModel.value = model as { entity: IEntity };
    if (model.is_feedback_root) {
      feedbackIncidentRootApi(true);
      return;
    }
    state.feedbackCauseShow.value = true;
  };

  /** 根因变化 */
  const handleFeedBackChange = async () => {
    await topoData.getGraphData();
    renderGraphAccess.renderGraphCallback();
    state.feedbackCauseShow.value = false;

    // 刷新节点概览数据
    setTimeout(() => {
      handleViewServiceFromTop();
    }, 500);
  };

  // ---------------------------------------------------------------------------
  // 聚合配置交互
  // ---------------------------------------------------------------------------

  /** 聚合规则变化 */
  const handleUpdateAggregateConfig = async config => {
    topoData.aggregateConfig.value = config.aggregate_config ?? {};
    topoData.autoAggregate.value = config.auto_aggregate;
    topoData.aggregateCall.value = config.aggregate_call ?? true;
    topoData.aggregateVersion.value = config.aggregate_version ?? false;
    await topoData.getGraphData();
    renderGraphAccess.renderGraphCallback();
  };

  // ---------------------------------------------------------------------------
  // 缩放交互
  // ---------------------------------------------------------------------------

  const handleResetZoom = () => {
    // playing 期间禁止重置比例
    if (state.isPlay.value) return;
    const g = graph();
    state.zoomValue.value = 10;
    g.zoomTo(1);
    g.moveTo(0, 0);
    localStorage.setItem('failure-topo-zoom', String(state.zoomValue.value));
  };

  /** 画布缩放 */
  const handleZoomChange = value => {
    const g = graph();
    if (g?.zoomTo) {
      g.zoomTo(value / 10);
      localStorage.setItem('failure-topo-zoom', String(value));
      state.zoomValue.value = value;
    }
  };

  const handleUpdateZoom = val => {
    if (state.isPlay.value) {
      return;
    }
    const value = Math.max(MIN_ZOOM, state.zoomValue.value + Number(val));
    state.zoomValue.value = state.zoomValue.value + Number(val);
    handleZoomChange(value);
  };

  // ---------------------------------------------------------------------------
  // UI 控制交互
  // ---------------------------------------------------------------------------

  /** 收起查看资源 或者 节点/边概览 */
  const handleCollapseChange = (isResourceGraph = false) => {
    if (isResourceGraph) {
      state.showResourceGraph.value = false;
    } else {
      state.showServiceOverview.value = false;
    }
    state.resourceEdgeId.value = '';
  };

  /** 图例展示 */
  const handleShowLegend = () => {
    state.showLegend.value = !state.showLegend.value;
    localStorage.setItem('showLegend', String(state.showLegend.value));
  };

  /** 关闭左侧 Vue tips + G6 tooltip（资源图 tips 打开时也会调用） */
  const handleHideTooltips = () => {
    state.tooltipCompRef.value?.hide?.();
    g6Tooltip()?.hide?.();
  };

  // ---------------------------------------------------------------------------
  // 详情跳转交互
  // ---------------------------------------------------------------------------

  const handleToDetailSlider = (node: ITopoNode) => {
    state.detailInfo.value = node;
    // clone 后补充告警面板所需字段
    const alarmData = cloneDeep(node) as ITopoNode & { id?: string; nodeId?: string };
    alarmData.nodeId = node.id;
    alarmData.id = node.alert_ids[0];
    // window.__BK_WEWEB_DATA__?.showDetailSlider?.(alarmData);
    alarmData.id &&
      state.updateAlarmDetailData({
        // ITopoNode.bk_biz_id 为 string，告警面板入参为 number；保持原运行时取值
        bk_biz_id: (alarmData.bk_biz_id ?? window.cc_biz_id ?? window.bk_biz_id) as number,
        id: alarmData.id,
      });
  };

  const handleRootToSpan = () => {
    const rootNode = topoData.topoRawData.value.nodes.find(node => node.entity.is_root);
    rootNode && goToTracePage(rootNode.entity, 'traceDetail');
  };

  /** 跳转 trace 检索页 */
  const goToTracePage = (entity: IEntity, type: string) => {
    const { origin, pathname } = window.location;
    const baseUrl = state.bkzIds.value[0] ? `${origin}${pathname}?bizId=${state.bkzIds.value[0]}` : '';

    // 选择对应的链接处理器
    const linkHandleByType = typeToLinkHandle.SpanExplore;
    // 获取查询参数
    const query = linkHandleByType.query(entity, type);

    const queryString = Object.keys(query)
      .map(key => `${key}=${query[key]}`)
      .join('&');
    window.open(`${baseUrl}#${linkHandleByType.path()}?${queryString}`, '_blank');
  };

  const handleToDetailTab = (node: ITopoNode) => {
    const { alert_display, alert_ids } = node;
    const name = alert_display?.alert_name || '';
    const len = alert_ids.length;
    const alertObj = {
      ids: `告警ID: ${alert_ids.join(' OR 告警ID: ')}`,
      label: `${name} 等共 ${len} 个告警`,
    };
    emit('toDetailTab', alertObj);
  };

  return {
    // 导航计算属性
    navSelectNode,
    // 辅助函数（供 initGraph / renderGraph 使用）
    getCanvasByPoint,
    toFrontAnomalyEdge,
    clearEdgeState,
    clearAllStats,
    highlightSelectedNode,
    MIN_ZOOM,
    // 节点详情 tooltip
    handleNodeInfoTooltip,
    handleNodeTipAction,
    // 边高亮交互
    setHighlightEdge,
    handleHighlightEdge,
    // 服务概览 / 资源拓扑交互
    handleViewServiceFromTopo,
    handleViewServiceFromResource,
    handleViewServiceFromTop,
    handleViewResource,
    // 反馈根因交互
    handleFeedBack,
    handleFeedBackChange,
    // 聚合配置交互
    handleUpdateAggregateConfig,
    // 缩放交互
    handleResetZoom,
    handleZoomChange,
    handleUpdateZoom,
    // UI 控制交互
    handleCollapseChange,
    handleShowLegend,
    handleHideTooltips,
    // 详情跳转交互
    handleToDetailSlider,
    handleRootToSpan,
    goToTracePage,
    handleToDetailTab,
  };
}

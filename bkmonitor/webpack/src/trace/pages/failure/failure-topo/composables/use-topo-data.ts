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
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */

/**
 * @file 拓扑图数据管理 Composable
 * @description 负责管理 FailureTopo 组件的拓扑数据获取、缓存、格式化和布局计算
 *
 * ## 职责
 * - 管理 topoRawDataCache / topoRawData / 聚合配置等数据状态
 * - API 数据获取（getGraphData）与格式化（formatResponseData 等）
 * - 拓扑布局计算（resolveLayout）
 * - 视口辅助函数（moveToCenterIfNeeded）
 * - 自动刷新定时器（refreshTimeout）
 *
 * ## 依赖注入
 * - state: 从 useTopoState 接收响应式状态
 * - graphAccess: GraphAccess — 通过 getGraph() 读取当前 Graph 实例
 * - initGraphCallback: 延迟注册的回调，在 topoRawData.value 赋值后触发初始化（不在 .finally() 中，确保数据已就绪）
 */

import { type Ref, ref as deepRef } from 'vue';

import { incidentTopology } from 'monitor-api/modules/incident';
import { deepClone } from 'monitor-common/utils/utils.js';
import { useI18n } from 'vue-i18n';

import TopoLayout from '../graph/elkjs-utils';
import { historyCombos, prepareHistoryFrames, validateTopology } from '../graph/topology-history';
import { topologyEdgeId } from '../snapshot-analysis';

import type { GraphAccess, RenderGraphAccess } from '../types/composable';
import type { ErrorData, TopoRawDataCache } from '../types/g6';
import type { IEdge, ITopoCombo, ITopoData, ITopoNode } from '../types/topo';
import type { Graph } from '@antv/g6';

// ============================================================================
// 类型定义
// ============================================================================

/** useTopoData 需要从 useTopoState 接收的状态子集 */
export interface TopoDataState {
  errorData: Ref<ErrorData>;
  incidentId: Ref<string>;
  isPlay: Ref<boolean>;
  loading: Ref<boolean>;
  nodeEntityId: Ref<string>;
  nodeEntityName: Ref<string>;
  refreshTime: Ref<number>;
  resourceNodeId: Ref<string>;
  timelinePosition: Ref<number>;
  wrapRef: Ref<HTMLDivElement | undefined>;
}

export type UseTopoDataReturn = ReturnType<typeof useTopoData>;

/**
 * formatResponseData 入参：接近完整拓扑的 API raw 结构
 * 字段均可选，函数内会用默认空数组兜底并就地改写 comboId
 */
type FormatResponseInput = Partial<ITopoData> & { sub_combos?: ITopoCombo[] };

/**
 * 布局计算入参：完整拓扑数据 + 可选 sub_combos（API/缓存帧可能带该字段）
 * 与 ITopoData 对齐，避免 resolveLayout 继续使用 any
 */
type LayoutInput = ITopoData & { sub_combos?: ITopoCombo[] };

// ============================================================================
// Composable
// ============================================================================

/** resolveLayout 的返回结构：拓扑布局结果 + 回写坐标后的拓扑数据 */
type ResolveLayoutResult = {
  data: LayoutInput;
  latestLayout?: ITopoData;
  /** 容器布局树，具体结构由 TopoLayout 决定，此处不强制展开 */
  layouted: unknown;
};

export function useTopoData(state: TopoDataState, graphAccess: GraphAccess) {
  const { t } = useI18n();
  // ---------------------------------------------------------------------------
  // 数据状态（从 use-topo-state 迁移而来）
  // ---------------------------------------------------------------------------

  /** 拓扑原始数据缓存，包含 diff（差异帧列表）、latest（最新帧）、complete（完整数据） */
  const topoRawDataCache = deepRef<TopoRawDataCache>({
    diff: [],
    latest: { nodes: [] },
    complete: { nodes: [], combos: [], edges: [] },
  });

  /** 当前拓扑完整原始数据（格式化后的），用于查找节点/边、判断根因等 */
  const topoRawData = deepRef<ITopoData | null>(null);

  /** 是否自动聚合同类节点，默认开启 */
  const autoAggregate = deepRef<boolean>(true);

  /** 聚合配置参数，传递给 formatTopoData 的聚合逻辑 */
  const aggregateConfig = deepRef<Record<string, any>>({});

  /** 是否调用关系聚合，默认开启 */
  const aggregateCall = deepRef<boolean>(true);

  /** 是否部署版本聚合，默认关闭 */
  const aggregateVersion = deepRef<boolean>(false);

  // ---------------------------------------------------------------------------
  // 模块内部非响应式变量
  // ---------------------------------------------------------------------------

  /** 自动刷新定时器 ID */
  let refreshTimeout: null | ReturnType<typeof setTimeout> = null;

  // ---------------------------------------------------------------------------
  // 回调注册（用于打破 getGraphData ↔ initGraph 循环依赖）
  // ---------------------------------------------------------------------------

  let _initGraphCallback: (() => void) | null = null;
  let _renderGraphCallback: null | RenderGraphAccess['renderGraphCallback'] = null;

  /** 延迟注册 initGraph 回调，由主文件在定义 initGraph 后调用 */
  function registerInitGraphCallback(cb: () => void) {
    _initGraphCallback = cb;
  }

  /** 注册数据刷新后的画布重绘回调，由主文件在定义 renderGraph 后调用 */
  function registerRenderGraphCallback(cb: RenderGraphAccess['renderGraphCallback']) {
    _renderGraphCallback = cb;
  }

  /** 组件卸载时清空回调引用，释放闭包持有的大量 composable state */
  function cleanupData() {
    _initGraphCallback = null;
    _renderGraphCallback = null;
  }

  // ---------------------------------------------------------------------------
  // 纯数据变换函数（无 ref/let/graph 依赖）
  // ---------------------------------------------------------------------------

  /**
   * 清洗 ComboID 避免重复 ID 导致绘制错误
   * API 返回数据 ComboID 和 nodeID 会重复
   * @param data 接近 ITopoData 的 API raw（含可选 sub_combos），就地改写节点/combo
   */
  const formatResponseData = (data: FormatResponseInput) => {
    const { combos = [], nodes = [], sub_combos = [] } = data || {};
    // biome-ignore lint/complexity/noForEach: preserve mutation-oriented iteration
    nodes.forEach(node => {
      Object.assign(node, {
        width: 90,
        height: 92,
        // getComboId 入参为 string，可选字段统一转字符串或空串
        comboId: TopoLayout.getComboId(node.comboId != null ? String(node.comboId) : ''),
        subComboId: TopoLayout.getComboId(node.subComboId != null ? String(node.subComboId) : ''),
      });
    });
    combos.forEach(formatComboOption);
    sub_combos.forEach(formatSubcomboOption);
  };

  /** 为 sub_combo 添加 ID / comboId / isCombo 标记（就地 Object.assign，入参用 ITopoCombo） */
  const formatSubcomboOption = (combo: ITopoCombo) => {
    // getComboId 入参为 string，ITopoCombo.id 可能为 number，统一转字符串
    Object.assign(combo, {
      id: TopoLayout.getComboId(String(combo.id)),
      isCombo: true,
      comboId: TopoLayout.getComboId(combo.comboId != null ? String(combo.comboId) : ''),
    });
  };

  /** 为 combo 添加样式、label 配置等展示属性（就地 Object.assign，入参用 ITopoCombo） */
  const formatComboOption = (combo: ITopoCombo) => {
    // getComboId 入参为 string，ITopoCombo.id 可能为 number，统一转字符串
    Object.assign(combo, {
      id: TopoLayout.getComboId(String(combo.id)),
      isCombo: true,
      comboId: TopoLayout.getComboId(combo.comboId != null ? String(combo.comboId) : ''),
      type: 'rect',
      style: {
        cursor: 'grab',
        fill: '#1D2024',
        radius: 4,
        stroke: '#333333',
      },
      labelCfg: {
        style: {
          fill: '#C4C6CC',
          fontSize: 12,
        },
      },
    });
  };

  // ---------------------------------------------------------------------------
  // 视口辅助函数（参数全显式传入，无闭包依赖）
  // ---------------------------------------------------------------------------

  /** 按可见泳道居中，避免隐藏的历史图元参与 G6 的整图包围盒计算。 */
  function moveToCenterIfNeeded(graph: Graph, itemId: string, containerWidth: number, containerHeight: number) {
    const root = graph.getCombos().find(combo => combo.isVisible() && !combo.getModel().parentId);
    if (!root) return;
    const zoom = graph.getZoom();
    const origin = graph.getCanvasByPoint(0, 0);
    let x = containerWidth / 2 - root.getModel().x * zoom;
    let y = 0;
    const item = itemId && graph.findById(itemId);
    if (item?.isVisible()) {
      const b = item.getBBox();
      if (b.minX * zoom + x < 0 || b.maxX * zoom + x > containerWidth) {
        x = (containerWidth - (b.minX + b.maxX) * zoom) / 2;
      }
      if (b.maxY * zoom > containerHeight) y = (containerHeight - (b.minY + b.maxY) * zoom) / 2;
    }
    graph.translate(x - origin.x, y - origin.y);
  }

  // ---------------------------------------------------------------------------
  // 布局计算
  // ---------------------------------------------------------------------------

  /**
   * 拓扑布局计算，返回布局后的数据和布局坐标
   * @param data 完整拓扑 + 可选 sub_combos；内部深拷贝后回写坐标
   */
  const resolveLayout = (data: LayoutInput): Promise<ResolveLayoutResult> => {
    const graph = graphAccess.getGraph();
    const copyData = JSON.parse(JSON.stringify(data)) as LayoutInput;
    return TopoLayout.layoutTimeline(copyData, graph?.getWidth() ?? 0, topoRawDataCache.value.diff);
  };

  // ---------------------------------------------------------------------------
  // 数据获取（核心 API 调用）
  // ---------------------------------------------------------------------------

  /** 获取拓扑数据，处理 API 响应、错误、刷新定时器 */
  const getGraphData = async (isAutoRefresh = false) => {
    state.loading.value = !isAutoRefresh;
    if (!state.wrapRef.value) return;
    clearTimeout(refreshTimeout!);
    const lastFrame = topoRawDataCache.value.diff[topoRawDataCache.value.diff.length - 1];
    const params: Record<string, any> = {
      id: state.incidentId.value,
      auto_aggregate: autoAggregate.value,
      aggregate_cluster: aggregateCall.value,
      aggregate_version: aggregateVersion.value,
      only_diff: true,
      start_time: isAutoRefresh && lastFrame ? lastFrame.create_time + 1 : state.incidentId.value.substr(0, 10),
    };
    // 手动聚合时，才传 aggregate_config
    if (!autoAggregate.value) {
      params.aggregate_config = aggregateConfig.value;
    }
    let isCancelled = false;
    const renderData = await incidentTopology(params, { needMessage: false, needCancel: true })
      .then(res => {
        const { latest, diff, complete } = res;
        if (isAutoRefresh && diff.length === 0 && lastFrame) return;
        complete.combos = historyCombos(complete, latest);
        validateTopology(complete);
        formatResponseData(complete);
        const { combos = [], edges = [], nodes = [], sub_combos = [] } = complete || {};
        state.errorData.value.isNoData = combos.length === 0;
        state.errorData.value.isError = false;
        state.errorData.value.msg = res.message || '';
        TopoLayout.setSubCombosMap(TopoLayout.getSubComboCountMap(nodes));
        const resolvedCombos = [...combos, ...TopoLayout.resolveSumbCombos(sub_combos)];
        prepareHistoryFrames(diff);
        topoRawDataCache.value.diff = diff;
        topoRawDataCache.value.latest = latest;
        topoRawDataCache.value.complete = { ...complete, combos: resolvedCombos };
        const diffLen = topoRawDataCache.value.diff.length;
        state.timelinePosition.value = Math.max(0, diffLen - 1);
        return TopoLayout.getTopoRawData(resolvedCombos, edges, nodes);
      })
      .catch(err => {
        // 被 needCancel 取消的请求，标记后跳过，保持 loading 状态等待后续请求完成
        if (!err) {
          isCancelled = true;
          return;
        }
        state.errorData.value.isError = true;
        state.errorData.value.msg =
          err.message === 'INVALID_TOPOLOGY_HISTORY'
            ? t('图谱数据不完整，请刷新重试')
            : err.data?.error_details
              ? err.data.error_details.overview
              : err.message;
        state.errorData.value.isNoData = false;
      })
      .finally(() => {
        // 被取消的请求不执行 finally 逻辑，保持 loading 不变
        if (isCancelled) return;

        state.loading.value = false;
        if (state.refreshTime.value !== -1) {
          refreshTimeout = setTimeout(() => {
            getGraphData(true);
          }, state.refreshTime.value);
        }
      });
    if (!renderData) return;
    topoRawData.value = renderData as ITopoData;
    // 首次加载且 graph 尚未创建时，触发 initGraph（此时 topoRawData.value 已赋值）
    const existingGraph = graphAccess.getGraph();
    if (!existingGraph && _initGraphCallback) {
      _initGraphCallback();
    } else if (isAutoRefresh && existingGraph && _renderGraphCallback) {
      // 自动刷新需要同步重绘，否则缓存和画布会停留在刷新前的拓扑状态。
      _renderGraphCallback(topoRawDataCache.value.complete, true);
    }
    const rootNode = topoRawData.value.nodes.find(node => node.entity.is_root);
    if (!state.resourceNodeId.value && rootNode) {
      state.resourceNodeId.value = rootNode.id;
      state.nodeEntityId.value = rootNode.entity.entity_id;
      state.nodeEntityName.value = rootNode.entity.entity_name;
    }
  };

  // ---------------------------------------------------------------------------
  // 刷新定时器管理
  // ---------------------------------------------------------------------------

  /** 清除自动刷新定时器 */
  function clearRefreshTimeout() {
    clearTimeout(refreshTimeout!);
  }

  /** 设置刷新时间并重启定时器 */
  const handleChangeRefleshTime = (RefleshTime: number) => {
    clearTimeout(refreshTimeout!);
    state.refreshTime.value = RefleshTime;
    if (RefleshTime !== -1 && !state.isPlay.value) {
      refreshTimeout = setTimeout(() => getGraphData(true), RefleshTime);
    }
  };

  // ---------------------------------------------------------------------------
  // 边数据处理辅助（供 interaction composable 使用）
  // ---------------------------------------------------------------------------

  /**
   * 处理单个边的公共逻辑，构造边关联节点数据
   * @returns 保留稳定 id、补充两端节点的边模型
   */
  const processEdge = (edge: IEdge, nodes: ITopoNode[], isAggregatedEdge = false): IEdge => {
    const model = deepClone(edge) as IEdge;
    model.id = topologyEdgeId(edge);
    const getEntityData = (prefix: string) =>
      isAggregatedEdge
        ? {
            entity: {
              is_anomaly: model[`${prefix}_is_anomaly`],
              is_on_alert: model[`${prefix}_is_on_alert`],
              entity_name: model[`${prefix}_name`],
              entity_type: model[`${prefix}_type`],
            },
          }
        : {};

    const targetModel = nodes.find(item => item.id === model.target);
    const sourceModel = nodes.find(item => item.id === model.source);
    // 聚合边会用 getEntityData 补齐 entity，再与源/目标节点合并，结果按 ITopoNode 使用
    model.nodes = [
      {
        ...getEntityData('source'),
        ...sourceModel,
        events: model.events || [],
      },
      {
        ...getEntityData('target'),
        ...targetModel,
        events: model.events || [],
      },
    ] as any;

    return model;
  };

  /** 整合与指定 nodeId 关联的边数据（含聚合边） */
  const filterEdges = (edges: IEdge[], nodes: ITopoNode[], nodeId: string): IEdge[] => {
    const result: IEdge[] = [];
    const checkAndProcess = (edge: IEdge, isAggregated = false) => {
      if (edge.source === nodeId || edge.target === nodeId) {
        result.push(processEdge(edge, nodes, isAggregated));
      }
      edge.aggregated_edges?.forEach(child => {
        checkAndProcess(child, true);
      });
    };

    // biome-ignore lint/complexity/noForEach: preserve mutation-oriented iteration
    edges.forEach(mainEdge => {
      checkAndProcess(mainEdge);
    });
    return result;
  };

  // ---------------------------------------------------------------------------
  // 查找边辅助函数（供时间轴 composable 使用）
  // ---------------------------------------------------------------------------

  /**
   * 按稳定边标识匹配，保留同一对节点之间的不同关系。
   */
  const findEdges = (edges: IEdge[], target: IEdge): IEdge | undefined => {
    return edges.find(item => topologyEdgeId(item) === topologyEdgeId(target));
  };

  return {
    // 数据状态
    topoRawDataCache,
    topoRawData,
    autoAggregate,
    aggregateConfig,
    aggregateCall,
    aggregateVersion,
    // 纯数据变换
    formatComboOption,
    formatSubcomboOption,
    // 视口辅助
    moveToCenterIfNeeded,
    // 布局计算
    resolveLayout,
    // 数据获取
    getGraphData,
    registerInitGraphCallback,
    registerRenderGraphCallback,
    cleanupData,
    // 刷新定时器
    handleChangeRefleshTime,
    clearRefreshTimeout,
    // 边数据处理
    filterEdges,
    findEdges,
  };
}

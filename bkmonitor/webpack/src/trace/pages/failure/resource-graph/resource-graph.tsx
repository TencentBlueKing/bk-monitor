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
import { type Ref, defineComponent, nextTick, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue';

import { type ICombo, Arrow, Graph, registerCombo, registerEdge, registerLayout, registerNode } from '@antv/g6';
import { addListener, removeListener } from '@blueking/fork-resize-detector';
import { Loading } from 'bkui-vue';
import { incidentTopologyUpstream } from 'monitor-api/modules/incident';
import { random } from 'monitor-common/utils/utils.js';
import { debounce } from 'throttle-debounce';
import { useI18n } from 'vue-i18n';

import ExceptionComp from '../../../components/exception';
import { isDirectedEdge } from '../failure-topo/edge-relation';
import { getNodeTypeSvg, NODE_TYPE_ICON_FALLBACK_TEXT, NODE_TYPE_SVG } from '../failure-topo/node-type-svg';
import FailureTopoTooltips from '../failure-topo/tooltip/failure-topo-tooltips';
import TopoTooltip from '../failure-topo/tooltip/resource-tooltip-plugin';
import {
  getApmServiceType,
  getNodeAttrs,
  measureTopoText,
  resolveNodeFill,
  TOPO_NODE_FONT,
} from '../failure-topo/utils';
import { checkIsRoot, useIncidentInject } from '../utils';
import { registerDragCanvasMoveBase, registerScrollCanvasBase } from './g6-behaviors';
import { createGraphData } from './resource-data';

import type { IEdge, ITopoCombo, ITopoData, ITopoNode } from '../failure-topo/types/topo';

import './resource-graph.scss';

export default defineComponent({
  name: 'ResourceGraph',
  props: {
    resourceNodeId: {
      type: String,
      default: '',
    },
    entityId: {
      type: String,
      default: '0#0.0.0.0',
    },
    entityName: {
      type: String,
      default: '',
    },
    content: {
      type: String,
      default: '',
    },
    modelData: {
      type: Object,
      default: () => {},
    },
  },
  emits: ['hideToolTips', 'collapseResource', 'viewService'],
  setup(props, { emit }) {
    const { t } = useI18n();
    const graphRef = ref<HTMLElement>(null);
    const graphData = ref<ITopoData>({
      nodes: [],
      combos: [],
      edges: [],
    });
    /** 子combo位置前一个节点的位置 */
    let openNodePrev = null;
    /** 子combo位置之后的节点 */
    let nextNodes = [];
    let tooltips = null;
    const openAggregatedComboMap = {};
    /** 缓存所有节点的位置 */
    let maxNodeWidth = 0;
    const tooltipsModel = shallowRef();
    const tooltipsEdge: Ref<IEdge> = shallowRef();
    const tooltipsType = ref<string>('node');
    const tooltipsRef = ref<InstanceType<typeof FailureTopoTooltips>>();
    const incidentId = useIncidentInject();
    const loading = ref<boolean>(false);
    let graph: Graph;
    // 右侧画布数据获取检测
    const exceptionData = ref({
      showException: true,
      type: '',
      msg: '',
    });
    /** 检测文字长度 */
    const accumulatedWidth = (text, maxWidth = 80) => {
      const context = graph.get('canvas').get('context'); // 获取canvas上下文用于测量文本
      const textWidth = context.measureText(text).width;

      if (textWidth > maxWidth) {
        let truncatedText = '';
        let accumulatedWidth = 0;

        // 逐个字符检查，直到累计宽度超过最大宽度，然后截断
        for (const char of text) {
          accumulatedWidth += context.measureText(char).width;
          if (accumulatedWidth > maxWidth) break;
          truncatedText += char;
        }
        return `${truncatedText}...`;
      }
      return text;
    };
    /** 渲染g6 */
    const renderGraph = () => {
      // graph 未创建或已销毁时直接返回，避免 null.data
      if (!graph || graph.get?.('destroyed')) return;
      graph.data(JSON.parse(JSON.stringify(graphData.value)));
      graph.render();
      if (props.resourceNodeId) {
        const node = graph.findById(props.resourceNodeId);
        node && graph.setItemState(node, 'running', true);
      }
    };

    /** 删除展开的combo 并清除combo的信息 */
    const deleteChildCombo = (comboItem, needUpdate = true) => {
      maxNodeWidth = 0;
      const comboModel = comboItem.getModel();
      graphData.value.combos = graphData.value.combos.filter(combo => combo && combo.id !== comboModel.id);
      const node: ITopoNode = graphData.value.nodes.find(item => {
        return item.id === comboModel.aggregated_node;
      });
      const filterId = node.comboId;
      node.comboId = node.originComboId as string;
      node.showAggregated = false;
      node.aggregated_nodes = node.aggregated_nodes_copy as ITopoNode[];
      graphData.value.nodes = graphData.value.nodes.filter(node => node.comboId !== filterId);
      graphData.value.edges.forEach(edge => {
        if (edge.oldSource) {
          edge.source = edge.oldSource as string;
          edge.aggregatedCombo = false;
        }
        if (edge.oldTarget) {
          edge.target = edge.oldTarget as string;
          edge.aggregatedCombo = false;
        }
      });
      openAggregatedComboMap[node.originComboId] = false;
      if (!needUpdate) return;
      graph.clear();
      renderGraph();
    };
    /** 创建聚合combo 保存节点前后关系 修改节点与边的关系 */
    const createdChildCombo = (nodeItem: any) => {
      const combos = graph.getCombos();
      const model = nodeItem.getModel();
      if (openAggregatedComboMap[model.comboId]) {
        const combo = combos.find(item => item.getModel().id === openAggregatedComboMap[model.comboId]);
        deleteChildCombo(combo, false);
      }
      const nodeBBox = nodeItem.getBBox();
      const comboNodes = graphData.value.nodes.filter(node => node.comboId === model.comboId);
      const nodeIndex = comboNodes.findIndex(item => item.id === model.id); // JSON.parse(JSON.stringify(graphData.value.nodes.find(item => item.id === model.id)));
      const node = comboNodes[nodeIndex];
      /** 缓存节点前后关系 用于修正坐标 */
      openNodePrev = comboNodes[nodeIndex - 1] || null;
      nextNodes = comboNodes.slice(nodeIndex + 1, comboNodes.length);
      graphData.value.edges.forEach(edge => {
        if (edge.source === model.id) {
          edge.oldSource = edge.source;
          edge.source = node.comboId + node.id;
          edge.aggregatedCombo = true;
        } else if (edge.target === model.id) {
          edge.oldTarget = edge.target;
          edge.target = node.comboId + node.id;
          edge.aggregatedCombo = true;
        }
        edge.sourceAnchor = 0;
        edge.targetAnchor = 0;
      });

      const len = node.aggregated_nodes.length;
      const aggregateNodes = [];
      /** 创建一个用于展开子节点的combo */
      const combo: ITopoCombo = {
        comboId: node.comboId,
        id: node.comboId + node.id,
        parentId: node.comboId,
        aggregated_node: node.id,
        collapse: false,
        x: nodeBBox.x + ((len + 10) * 50) / 2 + 46,
        y: nodeBBox.y + 30,
        anchorPoints: [[0.5, 1]],
        fixSize: [(len + 1) * 100, 40],
        style: {
          radius: 40,
          padding: 0,
          stroke: '#979797', // 描边颜色
          lineWidth: 2, // 描边宽度
          lineDash: [4, 4], // 虚线的模式，表示线段长为 4，间隔为 4
        },
      };
      /** 将聚合子节点展开comboid设置为展开的combo */
      node.originComboId = node.comboId;
      node.comboId = node.comboId + node.id;
      node.showAggregated = true;
      node.aggregated_nodes.forEach(item => {
        const { is_anomaly } = item.entity;
        item.status = checkIsRoot(item.entity) || is_anomaly ? (checkIsRoot(item.entity) ? 'root' : 'error') : 'normal';
        item.comboId = node.comboId;
        item.showAggregated = true;
        item.type = 'resource-node';
        aggregateNodes.push(item);
      });
      graphData.value.nodes = graphData.value.nodes.concat(aggregateNodes);
      node.aggregated_nodes_copy = node.aggregated_nodes;
      node.aggregated_nodes = [];
      graphData.value.combos.push(combo);
      graphData.value.combos = graphData.value.combos.filter(combo => !!combo);
      openAggregatedComboMap[node.originComboId] = node.comboId;
      renderGraph();
    };
    /** 关闭弹窗， 主要用于左侧画布出现弹窗时关闭当前弹窗，避免出现2个 */
    const hideToolTips = () => {
      tooltipsRef?.value?.hide?.();
      tooltips?.hide?.();
    };
    /** 自定义节点 */
    const registerCustomNode = () => {
      registerNode('resource-node', {
        afterDraw(cfg, group) {
          const { entity, is_feedback_root, alert_all_recorved } = cfg as any;
          const isRoot = checkIsRoot(entity);
          const nodeAttrs = getNodeAttrs(cfg as ITopoNode);
          if (isRoot || is_feedback_root) {
            const rootLabel = t('根因');
            const tagWidth = Math.max(40, measureTopoText(rootLabel, 14, 500) + 12);
            group.addShape('rect', {
              zIndex: 10,
              attrs: {
                x: -tagWidth / 2,
                y: 18,
                width: tagWidth,
                height: 22,
                radius: 11,
                lineWidth: 2,
                cursor: 'pointer',
                stroke: '#fff',
                fill: isRoot ? '#F55858' : '#FF9C01',
              },
              name: 'resource-node-rect',
            });
            group.addShape('text', {
              zIndex: 11,
              attrs: {
                x: 0,
                y: 29,
                textAlign: 'center',
                textBaseline: 'middle',
                text: rootLabel,
                fontSize: 14,
                fontWeight: 500,
                fontFamily: TOPO_NODE_FONT,
                fill: '#fff',
                ...nodeAttrs.textAttrs,
              },
              name: 'resource-node-text',
            });
          }
          if (entity.is_on_alert || alert_all_recorved) {
            const showRoot = isRoot || entity.is_feedback_root || is_feedback_root;
            const badgeOffset = (showRoot ? 28 : 22) - 2;
            group.addShape('circle', {
              attrs: {
                x: badgeOffset,
                y: -badgeOffset,
                zIndex: 10,
                lineWidth: 0,
                cursor: 'pointer',
                r: 10,
                fill: entity.is_on_alert ? '#F55858' : '#6C6F78',
              },
              name: 'topo-tag-border',
            });
            group.addShape('image', {
              zIndex: 12,
              attrs: {
                x: badgeOffset - 7,
                y: -badgeOffset - 7,
                width: 14,
                height: 14,
                cursor: 'pointer',
                img: NODE_TYPE_SVG.Alert,
              },
              draggable: true,
              name: 'topo-tag-img',
            });
          }
        },
        draw(cfg, group) {
          const { aggregated_nodes, entity, is_feedback_root, showAggregated } = cfg as any;
          // 是否为根因节点
          const isRoot = checkIsRoot(entity);
          // 是否展示根因节点或反馈根因节点
          const showRoot = isRoot || entity.is_feedback_root || is_feedback_root;
          const nodeAttrs = getNodeAttrs(cfg as ITopoNode);
          const isAggregated = aggregated_nodes.length > 0;
          const nodeRadius = showRoot ? 28 : 22;
          const iconSize = showRoot ? 36 : 28;
          let nodeShapeWrap = null;
          if (!showAggregated) {
            nodeShapeWrap = group.addShape('rect', {
              zIndex: 10,
              attrs: {
                x: showRoot ? -32 : -24,
                y: showRoot ? -32 : -26,
                lineWidth: 0,
                cursor: 'pointer',
                width: showRoot ? 64 : 48,
                height: showRoot ? 104 : isAggregated ? 72 : 78,
              },
              draggable: true,
              name: 'topo-node-shape-wrap',
            });
          }
          group.addShape('circle', {
            attrs: {
              cursor: 'pointer',
              r: nodeRadius + 8,
              lineWidth: 0,
              stroke: '#3974FF',
            },
            name: 'topo-node-running-shadow',
          });
          group.addShape('circle', {
            attrs: {
              cursor: 'pointer',
              r: nodeRadius + 4.5,
              lineWidth: 0,
              stroke: '#3974FF',
            },
            name: 'resource-node-running',
          });
          group.addShape('circle', {
            attrs: {
              cursor: 'pointer',
              r: nodeRadius + 1.5,
              lineWidth: 0,
              stroke: '#232529',
            },
            name: 'resource-node-hover-ring',
          });
          const nodeShape = group.addShape('circle', {
            zIndex: 10,
            attrs: {
              cursor: 'pointer',
              r: nodeRadius,
              lineWidth: 0,
              ...nodeAttrs.groupAttrs,
            },
            name: 'resource-node-shape',
          });
          if (showAggregated) nodeShapeWrap = nodeShape;
          const typeSvg = getNodeTypeSvg(getApmServiceType(entity));
          if (typeSvg) {
            group.addShape('image', {
              zIndex: 12,
              attrs: {
                x: -iconSize / 2,
                y: -iconSize / 2,
                width: iconSize,
                height: iconSize,
                cursor: 'pointer',
                img: typeSvg,
              },
              name: 'resource-node-img',
            });
          } else {
            group.addShape('text', {
              zIndex: 12,
              attrs: {
                x: 0,
                y: 0,
                text: NODE_TYPE_ICON_FALLBACK_TEXT,
                fontFamily: 'icon-monitor',
                fontSize: Math.round(iconSize * 0.56),
                fill: '#EAEBF0',
                textAlign: 'center',
                textBaseline: 'middle',
                cursor: 'pointer',
              },
              name: 'resource-node-img',
            });
          }
          if (isAggregated && !showRoot) {
            const countText = String(aggregated_nodes.length + 1);
            const badgeWidth = Math.max(20, countText.length * 8 + 8);
            const badgeAnomaly = (cfg as ITopoNode).anomaly_count > 0 || entity.is_anomaly;
            group.addShape('rect', {
              zIndex: 13,
              attrs: {
                x: -badgeWidth / 2,
                y: nodeRadius - 10,
                width: badgeWidth,
                height: 20,
                radius: 10,
                cursor: 'pointer',
                fill: '#232529',
                stroke: badgeAnomaly ? '#E54040' : '#8F9FBD',
                lineWidth: 1,
              },
              name: 'resource-aggregated-node-rect',
            });
            group.addShape('text', {
              zIndex: 14,
              attrs: {
                x: 0,
                y: nodeRadius,
                textAlign: 'center',
                cursor: 'pointer',
                textBaseline: 'middle',
                text: countText,
                fontSize: 12,
                fontWeight: 700,
                fill: badgeAnomaly ? '#faafaf' : 'rgba(255, 255, 255, 0.78)',
              },
              name: 'resource-aggregated-node-text',
            });
          }
          const typeText = accumulatedWidth(entity?.properties?.entity_show_type || entity.entity_type);
          const nameText = aggregated_nodes.length === 0 ? accumulatedWidth(entity.entity_name) : '';
          const typeY = showRoot ? 54 : 44;
          group.addShape('text', {
            zIndex: 11,
            attrs: {
              x: 0,
              y: typeY,
              textAlign: 'center',
              textBaseline: 'middle',
              cursor: 'pointer',
              text: typeText,
              fontSize: 12,
              fontFamily: TOPO_NODE_FONT,
              ...nodeAttrs.textNameAttrs,
            },
            name: 'resource-node-type-text',
          });
          nameText &&
            group.addShape('text', {
              zIndex: 11,
              attrs: {
                x: 0,
                y: showRoot ? 74 : 64,
                textAlign: 'center',
                cursor: 'pointer',
                textBaseline: 'middle',
                text: nameText,
                fontSize: 12,
                fontFamily: TOPO_NODE_FONT,
                ...nodeAttrs.textNameAttrs,
              },
              name: 'resource-node-name-text',
            });
          return nodeShapeWrap;
        },
        setState(name, value, item) {
          const group = item.getContainer();
          const model = item.getModel() as ITopoNode;
          const showRoot = checkIsRoot(model?.entity) || model?.entity?.is_feedback_root || model?.is_feedback_root;
          const nodeRadius = showRoot ? 28 : 22;
          const paintCircleFill = () => {
            const states = item.getStates?.() ?? [];
            const hoverOn = name === 'hover' ? Boolean(value) : states.includes('hover');
            const highlightOn = name === 'highlight' ? Boolean(value) : states.includes('highlight');
            const runningOn = name === 'running' ? Boolean(value) : states.includes('running');
            const shape = group.find(element => element.get('name') === 'resource-node-shape');
            shape?.attr({
              fill: resolveNodeFill(model, hoverOn || highlightOn || runningOn),
              stroke: 'transparent',
              lineWidth: 0,
            });
          };
          const paintFocusRing = (visible: boolean) => {
            const runningShape = group.find(element => element.get('name') === 'resource-node-running');
            const runningShadowShape = group.find(element => element.get('name') === 'topo-node-running-shadow');
            runningShape?.attr({
              lineWidth: visible ? 3 : 0,
              r: nodeRadius + 4.5,
              stroke: '#3974FF',
              strokeOpacity: visible ? 1 : 0,
            });
            runningShadowShape?.attr({
              lineWidth: visible ? 4 : 0,
              r: nodeRadius + 8,
              stroke: '#3974FF',
              strokeOpacity: visible ? 0.25 : 0,
            });
          };
          if (name === 'hover') {
            paintCircleFill();
            const hoverRing = group.find(element => element.get('name') === 'resource-node-hover-ring');
            hoverRing?.attr({
              lineWidth: value ? 3 : 0,
              r: nodeRadius + 1.5,
              stroke: '#232529',
              strokeOpacity: value ? 0.25 : 0,
              cursor: 'pointer',
            });
          } else if (name === 'running' || name === 'highlight') {
            const states = item.getStates?.() ?? [];
            const highlightOn = name === 'highlight' ? Boolean(value) : states.includes('highlight');
            const runningOn = name === 'running' ? Boolean(value) : states.includes('running');
            paintCircleFill();
            paintFocusRing(highlightOn || runningOn);
          } else if (name === 'dark') {
            group.attr({
              opacity: value ? 0.4 : 1,
            });
          }
        },
      });
    };
    /** 自定义combo */
    const registerCustomEdge = () => {
      registerEdge(
        'resource-edge',
        {
          afterDraw(cfg, group) {
            if (!cfg.count) return;
            // 获取图形组中的第一个图形，在这里就是边的路径图形
            const shape = group.get('children')[0];
            // 获取路径图形的中点坐标
            const midPoint = shape.getPoint(0.5);
            // 在中点增加一个矩形，注意矩形的原点在其左上角
            (cfg.count as number) > 1 &&
              group.addShape('rect', {
                zIndex: 10,
                attrs: {
                  // cursor: 'pointer',
                  width: 10,
                  height: 10,
                  cursor: 'point',
                  fill: 'rgba(58, 59, 61, 1)',
                  // x 和 y 分别减去 width / 2 与 height / 2，使矩形中心在 midPoint 上
                  x: midPoint.x - 5,
                  y: midPoint.y - 5,
                  radius: 5,
                },
              });
            (cfg.count as number) > 1 &&
              group.addShape('text', {
                zIndex: 11,
                attrs: {
                  x: midPoint.x,
                  y: midPoint.y,
                  cursor: 'point',
                  textAlign: 'center',
                  textBaseline: 'middle',
                  text: cfg.count,
                  fontSize: 12,
                  fill: '#fff',
                  // cursor: 'pointer'
                },
                name: 'resource-node-text',
              });
            // 如果展开的是子combo 需要修正下线的连接为，将线的连接位置改为combo的收起按钮的位置
            const { targetNode, sourceNode } = cfg as { sourceNode: any; targetNode: any };
            const targetNodeBBox = targetNode.getBBox();
            const sourceNodeBBox = sourceNode.getBBox();
            if (sourceNode.getType() === 'combo' && sourceNodeBBox.y < targetNodeBBox.y) {
              const cPath = shape.attrs.path[1];
              shape.attr('path', [['M', cfg.startPoint.x, cfg.startPoint.y + 7], cPath]);
            }
            if (targetNode.getType() === 'combo' && targetNode.y > sourceNodeBBox.y) {
              const cPath = shape.attrs.path[1];
              cPath[cPath.length - 1] = cPath[cPath.length - 1] + 7;
              shape.attr('path', [['M', cfg.startPoint.x, cfg.startPoint.y], cPath]);
            }
          },
          setState(name, value, item) {
            const { is_anomaly } = item.getModel();
            const highlightColor = is_anomaly ? '#F55555' : '#699DF4';
            const darkColor = is_anomaly ? '#F55555' : '#63656D';
            if (name === 'highlight') {
              const group = item.getContainer();
              const shape = group.get('children')[0];
              shape.attr('stroke', value ? highlightColor : darkColor);
              group.attr({
                opacity: value ? 1 : 0.4,
              });
              shape?.cfg?.endArrowShape?.attr({
                opacity: value ? 1 : 0.2,
                stroke: value ? highlightColor : darkColor,
                fill: value ? highlightColor : darkColor,
              });
            } else if (name === 'dark') {
              const group = item.getContainer();
              const shape = group.get('children')[0];
              setTimeout(() => {
                group.attr({
                  opacity: 1,
                });
                shape?.cfg?.endArrowShape?.attr({
                  opacity: 1,
                  fill: darkColor,
                  stroke: darkColor,
                });
              });
            }
          },
          update: undefined,
        },
        'quadratic'
      );
    };
    /** 注册资源拓扑图行为（拖拽 + 滚动），使用 dragMargin=0（无留白） */
    const registerSharedBehavior = () => {
      registerDragCanvasMoveBase({ dragMargin: 0 });
      registerScrollCanvasBase({ dragMargin: 0 });
    };
    /** 自定义combo */
    const registerCustomCombo = () => {
      registerCombo(
        'resource-combo',
        {
          labelPosition: 'left',
          labelAutoRotate: false,
          drawShape(cfg, group) {
            const keyShape = group.addShape('rect', {
              zIndex: 100,
              attrs: {
                fill: '#ddd',
                x: 0,
                y: 0,
              },
              name: 'resource-combo-shape',
            });
            const w = graph.getWidth();
            // const height = graph.getHeight();
            const { height } = document.querySelector('.resource-graph').getBoundingClientRect();
            const combos = graphData.value.combos.filter(combos => combos && !combos?.parentId);
            const comboxHeight = Math.max((height - 40) / combos.length, 120);
            if (cfg.groupName) {
              group.addShape('text', {
                zIndex: 101,
                attrs: {
                  x: -w / 2 + 8,
                  y: -comboxHeight / 2 + 5,
                  textAlign: 'left',
                  text: cfg.groupName,
                  fontSize: 12,
                  fontWeight: 400,
                  fill: '#979BA5',
                },
                name: 'resource-combo-title',
              });
            }
            group.addShape('text', {
              zIndex: 101,
              attrs: {
                x: -w / 2 + 8,
                y: 0,
                textAlign: 'left',
                text: cfg.title,
                fontSize: 12,
                fill: '#EAEBF0',
              },
              name: 'resource-combo-text',
            });
            if (cfg.anomaly_count) {
              group.addShape('text', {
                zIndex: 11,
                attrs: {
                  x: -w / 2 + 8,
                  y: 22,
                  textAlign: 'left',
                  text: cfg.anomaly_count,
                  fontSize: 12,
                  fontWeight: 700,
                  fill: '#FF6666',
                },
                name: 'resource-combo-text',
              });
            }
            group.addShape('text', {
              zIndex: 101,
              attrs: {
                x: -w / 2 + 8 + (cfg.anomaly_count ? 10 : 0),
                y: 22,
                textAlign: 'left',
                text: cfg.subTitle,
                fontSize: 12,
                fontWeight: 700,
                fill: '#EAEBF0',
              },
              name: 'resource-combo-count-text',
            });
            group.addShape('rect', {
              zIndex: 100,
              attrs: {
                x: -w / 2 + 80,
                y: -comboxHeight / 2 - 26,
                width: 1,
                height: comboxHeight + 40,
                fill: '#14161A',
              },
              name: 'resource-combo-bg',
            });
            group.addShape('rect', {
              zIndex: 100,
              attrs: {
                x: -w / 2 - 60,
                y: comboxHeight / 2 + 14, // 定位在combo底部
                width: w + 260,
                height: 1,
                fill: '#14161A',
              },
              name: 'resource-combo-bottom-border',
            });
            return keyShape;
          },
        },
        'rect'
      );
      registerCombo(
        'resource-child-combo',
        {
          labelPosition: 'left',
          labelAutoRotate: false,
          defaultExpandAll: false,
          drawShape(cfg, group) {
            const keyShape = group.addShape('rect', {
              zIndex: 10,
              attrs: {
                ...cfg.style,
                fill: '#313238',
                stroke: '#979BA5',
              },
              name: 'resource-combo-shape',
            });
            group.addShape('rect', {
              zIndex: 10,
              attrs: {
                x: -15,
                y: cfg.style.height - 16,
                width: 30,
                height: 16,
                cursor: 'pointer',
                radius: 8,
                fill: '#313238',
                stroke: '#979BA5',
              },
              name: 'resource-collapse-combo-rect',
            });
            group.addShape('text', {
              zIndex: 11,
              attrs: {
                x: 0,
                y: cfg.style.height - 9,
                textAlign: 'center',
                textBaseline: 'middle',
                cursor: 'pointer',
                text: '> <',
                fontWeight: 700,
                fontSize: 12,
                fill: '#C5C7CD',
              },
              name: 'resource-collapse-combo-img',
            });
            group.addShape('rect', {
              zIndex: 10,
              attrs: {
                x: -30,
                y: cfg.style.height - 20,
                width: 60,
                height: 26,
                cursor: 'pointer',
                fill: '#313238',
                opacity: 0,
                radius: 8,
                stroke: '#979BA5',
              },
              name: 'resource-collapse-combo-click-wrap',
            });
            return keyShape;
          },
          setState(name, _value, item) {
            const { nodes } = graph.getComboChildren(item as ICombo);
            if (name === 'highlight') {
              nodes.forEach(node => {
                graph.setItemState(node, 'dark', false);
                graph.setItemState(node, 'highlight', true);
              });
            } else if (name === 'dark') {
              nodes.forEach(node => {
                graph.clearItemStates(node, ['dark', 'highlight']);
              });
            }
          },
        },
        'rect'
      );
    };
    /** 自定义tips */
    const registerCustomTooltip = () => {
      tooltips = new TopoTooltip(
        {
          offsetX: 10,
          offsetY: 10,
          trigger: 'click',
          itemTypes: ['node', 'edge'],
          getContent: e => {
            const type = e.item.getType();
            const model = e.item.getModel();
            if (type === 'edge') {
              const { nodes = [] } = props.modelData;
              const targetModel = nodes.find(item => item.id === model.target);
              const sourceModel = nodes.find(item => item.id === model.source);
              tooltipsModel.value = [sourceModel, targetModel];
              tooltipsEdge.value = model as IEdge;
              model.nodes = [
                {
                  ...sourceModel,
                  entity: {
                    is_anomaly: model.source_is_anomaly,
                    is_on_alert: model.source_is_on_alert,
                    entity_name: model.source_name,
                    entity_type: model.source_type,
                  },
                  events: model.events || [],
                },
                {
                  ...targetModel,
                  events: model.events || [],
                },
              ];
              (model.aggregated_edges as ITopoNode[]).forEach(node => {
                node.id = random(10);
                const targetModel = nodes.find(item => item.id === node.target);
                const sourceModel = nodes.find(item => item.id === node.source);
                /** 聚合节点在nodes集合中第一层可能找不到直接取边中的信息制造entity */
                node.nodes = [
                  {
                    entity: {
                      is_anomaly: node.source_is_anomaly,
                      is_on_alert: node.source_is_on_alert,
                      entity_name: node.source_name,
                      entity_type: node.source_type,
                    },
                    ...sourceModel,
                    events: node.events || [],
                  },
                  {
                    entity: {
                      is_anomaly: node.target_is_anomaly,
                      is_on_alert: node.target_is_on_alert,
                      entity_name: node.target_name,
                      entity_type: node.target_type,
                    },
                    ...targetModel,
                    events: node.events || [],
                  },
                ];
              });
            } else {
              tooltipsModel.value = model as ITopoNode;
            }
            tooltipsType.value = type;
            return tooltipsRef.value.$el;
          },
        },
        e => {
          const { item } = e;
          const model: ITopoNode = item.getModel();
          if (item.getType() === 'node' && model.aggregated_nodes.length > 0) {
            return true;
          }
          if (['resource-aggregated-node-rect', 'resource-aggregated-node-text'].indexOf(e.target?.cfg?.name) !== -1)
            return true;
        }
      );
    };
    /** 自定义布局 */
    const registerCustomLayout = () => {
      registerLayout('resource-layout', {
        execute() {
          const { nodes, combos } = this;
          const nodeBegin = 80;
          const { height } = document.querySelector('.resource-graph').getBoundingClientRect();
          // const height = graph.getHeight();
          const combosArr = graphData.value.combos.filter(combos => {
            return !combos?.parentId;
          });
          const comboxHeight = Math.max((height - 40) / combosArr.length, 120);
          const nodeSize = 46;
          combos
            .filter(item => !item.parentId)
            .forEach((combo, comboIndex) => {
              const comboNodes = nodes.filter(node => node.comboId.toString() === combo.id.toString());
              const xBegin = nodeBegin + nodeSize / 2;
              const yBegin = comboxHeight / 2 + comboIndex * comboxHeight;
              comboNodes.forEach((node, index) => {
                // node.fixSize = [width, comboxHeight];
                node.x = xBegin + index * 120;
                node.y = yBegin + 22;
                maxNodeWidth = Math.max(maxNodeWidth, node.x);
              });
            });
        },
      });
    };
    /** 获取数据 */
    const getTopologyUpstream = () => {
      if (!props.entityId) {
        exceptionData.value.showException = true;
        exceptionData.value.type = 'noData';
        exceptionData.value.msg = t('暂无数据');
        return;
      }
      loading.value = true;
      incidentTopologyUpstream(
        { id: incidentId.value, entity_id: props.entityId },
        {
          needMessage: false,
        }
      )
        .then(res => {
          exceptionData.value.showException = false;
          const { ranks, edges } = res;
          if (ranks.length === 0 && edges.length === 0) {
            graph?.destroy?.();
            graph = null;
            // 插件随 graph.destroy 一并销毁，避免后续 hide 打到已销毁实例
            tooltips = null;
            exceptionData.value.showException = true;
            exceptionData.value.type = 'noData';
            exceptionData.value.msg =
              res.message || (props.entityId.indexOf('Unknown') !== -1 ? t('第三方节点不支持查看从属') : t('暂无数据'));
          } else {
            exceptionData.value.showException = false;
          }

          const ranksMap = {};
          ranks.forEach(rank => {
            if (ranksMap[rank.rank_category.category_name]) {
              ranksMap[rank.rank_category.category_name].push(rank);
            } else {
              ranksMap[rank.rank_category.category_name] = [rank];
            }
          });
          graphData.value = createGraphData(ranksMap, edges);
          // 无数据仅展示异常态，不再 init/render（graphRef 已不在 DOM）
          if (exceptionData.value.showException) {
            return;
          }
          if (!graph) {
            setTimeout(() => {
              init();
              renderGraph();
            }, 100);
          } else {
            renderGraph();
          }
        })
        .catch(err => {
          if (err) {
            exceptionData.value.showException = true;
            exceptionData.value.type = 'error';
            exceptionData.value.msg = err.data?.error_details ? err.data.error_details.overview : err.message;
          }
        })
        .finally(() => {
          setTimeout(() => {
            loading.value = false;
          }, 300);
        });
    };
    watch(
      () => props.entityId,
      () => {
        getTopologyUpstream();
      },
      { immediate: true }
    );
    /** 计算combo宽度用于调整所有combo宽度保持一致 */
    const computedMaxWidth = (nodes, combos) => {
      const nodesW = nodes.map(node => {
        const bbox = node.getBBox();
        return bbox.maxX + bbox.width / 2;
      });
      const comboW = combos.map(combo => {
        const bbox = combo.getBBox();
        return bbox.maxX + bbox.width / 2;
      });
      return Math.max(Math.max.apply(null, nodesW), Math.max.apply(null, comboW));
    };
    /** 修复当前combo前后的节点的位置 */
    const fixComboPrevAndNext = (_nodes, combo) => {
      if (!combo) return {};
      const comboBBox = combo.getBBox();
      if (openNodePrev?.id) {
        const prevNode = graph.findById(openNodePrev.id).getBBox();
        /** 修复一次 防止点击展开的combo会根前一个节点重合 */
        graph.updateItem(combo, {
          x: prevNode.x + comboBBox.width / 2 + 80,
          y: prevNode.y + comboBBox.height / 2,
        });
      }
      /** 重排 combo后的节点 */
      if (nextNodes.length > 0) {
        nextNodes.forEach(node => {
          const graphNode = graph.findById(node.id);
          graph.updateItem(graphNode, {
            x: graphNode.getBBox().x + comboBBox.width + 24,
          });
        });
      }
      /** 重排combo内的节点 */
      const { nodes: childNodes } = graph.getComboChildren(combo);
      childNodes.forEach((node, index) => {
        const comboBBox = combo.getBBox();
        const xBegin = 100; /** 节点的宽度为46 名称为120 */
        const x = comboBBox.x + 65;
        const y = comboBBox.y + comboBBox.height / 2 - 12; /** 节点存在文字展示的问题需要减少一点偏移 */
        graph.updateItem(node, {
          x: x + index * xBegin,
          y,
        });
      });
    };
    /** 画布相关的 */
    const init = () => {
      if (!graphRef.value) return;
      const { width, height } = graphRef.value.getBoundingClientRect();
      registerCustomNode();
      registerCustomEdge();
      registerCustomCombo();
      registerSharedBehavior();
      registerCustomTooltip();
      registerCustomLayout();
      graph = new Graph({
        container: graphRef.value as HTMLElement,
        width,
        height,
        fitView: false,
        fitViewPadding: 0,
        groupByTypes: false,
        plugins: [tooltips],
        layout: {
          type: 'resource-layout',
          rankdir: 'BT',
          preventOverlap: true,
          minNodeSpacing: 20,
          ranksep: 40, // 设置层间距为 80
          nodesep: 30,
        },
        defaultNode: {
          type: 'circle',
          size: 40,
          style: {
            cursor: 'pointer',
          },
        },
        defaultEdge: {
          type: 'quadratic',
          size: 1,
          color: '#63656D',
          cursor: 'default',
        },
        defaultCombo: {
          // type: 'rect',
          type: 'resource-combo',
          style: {
            cursor: 'grab',
            fill: '#292A2B',
            radius: 0,
            lineWidth: 0,
          },
        },
        modes: {
          default: ['drag-canvas-move-base', 'custom-scroll-canvas-base'],
        },
      });
      /** 设置节点 边 combo */
      graph.node(node => {
        return {
          ...node,
          type: 'resource-node',
        };
      });
      graph.edge((cfg: any) => {
        const { is_anomaly } = cfg;
        const isDirected = isDirectedEdge(cfg);
        const color = is_anomaly ? '#F55555' : '#63656E';
        const edg = {
          ...cfg,
          shape: 'quadratic',
          style: {
            cursor: 'pointer',
            lineAppendWidth: 15,
            endArrow: isDirected
              ? {
                  path: Arrow.triangle(12, 12, 0),
                  d: 0,
                  fill: color,
                  stroke: color,
                  lineDash: [0, 0],
                }
              : false,
            stroke: color,
            lineWidth: is_anomaly ? 2 : 1,
            lineDash: is_anomaly ? [4, 2] : false,
          },
        };
        if (!cfg.color) return edg;
        return {
          ...edg,
          shape: 'quadratic',
          type: 'resource-edge',
          cursor: 'pointer',
        };
      });
      graph.combo(combo => {
        if (combo.parentId) {
          return {
            ...combo,
            type: 'resource-child-combo',
          };
        }
        return {
          ...combo,
          type: 'resource-combo',
        };
      });
      /** 重要 修复combo及节点的位置 */
      graph.on('afterlayout', () => {
        const combos = graph.getCombos();
        const filterCombos = combos.filter(item => !item.get('model').parentId);
        const graphWidth = graph.getWidth();
        const { height } = document.querySelector('.resource-graph').getBoundingClientRect();
        const comboxHeight = Math.max((height - 40) / filterCombos.length, 120);
        filterCombos.forEach(combo => {
          // 获取 Combo 中包含的节点和边的范围
          const nodeBegin = 80;
          const updateConfig = {
            size: [graphWidth, comboxHeight],
            x: graphWidth / 2 + 20,
          };
          graph.updateItem(combo, updateConfig);
          /** 修正node节点位置保证node节点不会出现在左侧title区域 */
          const { nodes, combos } = graph.getComboChildren(combo);
          const xBegin = nodeBegin + 50 / 2;
          const fixBegin = xBegin - 10;

          const fixPositionNode = nodes.find(node => {
            const nodeBbox = node.getBBox();
            return nodeBbox.x < fixBegin;
          });
          if (!fixPositionNode) {
            return;
          }
          nodes.forEach((node, index) => {
            const nodeBbox = node.getBBox();
            graph.updateItem(node, {
              x: nodeBbox.x < fixBegin && index < 1 ? xBegin : xBegin * (index + 1),
            });
          });
          fixComboPrevAndNext(nodes, combos[0]);
          maxNodeWidth = computedMaxWidth(nodes, combos);
        });
        /** 延迟修正，主要解决combo渲染后会因为节点导致宽度等变化，所以等渲染完后最后修复一次 */
        setTimeout(() => {
          /** combo的宽度随节点多少来决定，但是希望所有combo的宽度一致 */
          const comboWidthS = filterCombos.map(combo => {
            const bbox = combo.getBBox();
            return bbox.width;
          });
          const maxWidth = Math.max.apply(null, [...comboWidthS, graphWidth, maxNodeWidth + 60]);
          filterCombos.forEach((combo, index) => {
            const group = combo.getContainer();
            const model = combo.get('model');
            const bbox = combo.getBBox();
            const { nodes, combos } = graph.getComboChildren(combo);
            const prevBox = filterCombos[index - 1]?.getBBox();
            const padding = prevBox ? prevBox.y + prevBox.height : '';
            if (maxWidth > graphWidth) {
              // 增加170的combo宽度，确保combo展开时不会挡在左侧标题栏
              const mainWidth = maxWidth + 170;
              graph.updateItem(combo, {
                size: [mainWidth, comboxHeight],
                x: (maxWidth > graphWidth ? mainWidth : graphWidth) / 2,
                y: bbox.height / 2 + Number(padding) + 5,
              });
              let shape = null;
              /** 宽度变化后修复左侧标题栏位置 */
              group.find((e): any => {
                if (e.get('name') === 'resource-combo-count-text') {
                  e.attr({ x: -maxWidth / 2 - 73 + (model.anomaly_count ? 10 : 0) });
                } else if (e.get('name') === 'resource-combo-bg') {
                  e.attr({ x: -maxWidth / 2 + 15 });
                } else if (e.get('name') === 'resource-combo-bottom-border') {
                  e.attr({ x: -maxWidth / 2 - 120 });
                } else if (e.get('name') !== 'resource-combo-shape') {
                  e.attr({ x: -maxWidth / 2 - 73 });
                } else {
                  shape = e;
                }
                return false;
              });
              /** 修正node节点位置保证node节点不会出现在左侧title区域 */
              if (nodes.length) {
                const shapeBbox = shape.getBBox();
                const left = -shapeBbox.maxX + shapeBbox.width / 2 + 140;
                const node = nodes[0];
                const nodeBbox = node.getBBox();
                if (nodes.length > 2 && nodeBbox.x > left) {
                  nodes.forEach((node, index) => {
                    graph.updateItem(node, {
                      x: left + index * 120,
                    });
                  });
                }
                if (nodes.length === 1) {
                  graph.updateItem(node, {
                    x: graphWidth / 2 + 60,
                  });
                }
              }
            }
            /** 修复子combo中节点位置 */
            if (combos.length > 0) {
              fixComboPrevAndNext(nodes, combos[0]);
            }
          });
        }, 50);
      });
      /** 清除高亮的节点 */
      graph.on('click', e => {
        if (e.item?.getType() !== 'node') {
          clearAllStats();
        }
      });
      graph.on('node:mouseenter', e => {
        const { item } = e;
        if (['resource-node-type-text', 'resource-node-name-text'].includes(e.target.get('name'))) {
          return;
        }
        graph.setItemState(item, 'hover', true);
      });
      /** 清除高亮状态 */
      function clearAllStats() {
        graph.setAutoPaint(false);
        graph.getEdges().forEach(function (edge) {
          graph.clearItemStates(edge, ['dark', 'highlight']);
          // edge.toFront();
        });
        graph.getNodes().forEach(function (node) {
          graph.clearItemStates(node, ['dark', 'highlight']);
          node.toFront();
        });
        graph.paint();
        graph.setAutoPaint(true);
      }
      // 监听鼠标离开节点
      graph.on('node:mouseleave', e => {
        const nodeItem = e.item;
        graph.setItemState(nodeItem, 'hover', false);
      });
      /** 子combo点击收起 */
      graph.on('combo:click', e => {
        tooltips.hide();
        const { item, target } = e;
        if (
          [
            'resource-collapse-combo-click-wrap',
            'resource-collapse-combo-rect',
            'resource-collapse-combo-img',
          ].includes(target.cfg.name)
        ) {
          deleteChildCombo(item);
        }
        tooltips.hide();
      });
      graph.on('aftertranslate', e => {
        // 存储或更新图形平移后的状态
        graph.set('currentTransform', {
          x: e.x,
          y: e.y,
          k: graph.getZoom(),
        });
      });
      /** 点击tips时，关闭左侧打开的tips */
      graph.on('tooltipchange', ({ action }) => {
        action === 'show' && emit('hideToolTips');
      });
      /** 设置高亮 */
      graph.on('node:click', e => {
        const { target } = e;
        let nodeItem = e.item;
        if (['resource-aggregated-node-rect', 'resource-aggregated-node-text'].includes(target.cfg.name)) {
          tooltipsRef?.value?.hide?.();
          tooltips?.hide?.();
          graphData.value.combos.push(createdChildCombo(nodeItem) as any);
          return;
        }
        graph.setAutoPaint(false);
        const nodeModel = nodeItem.getModel();
        /** 如点击的节点是子combo中的节点 则将点击对象修改为子combo */
        if (nodeModel.showAggregated) {
          nodeItem = graph.findById((nodeModel as ITopoNode).comboId);
        }
        /** 更新节点状态 */
        graph.getNodes().forEach(function (node) {
          graph.clearItemStates(node, ['dark', 'highlight']);
          graph.setItemState(node, 'dark', true);
          node.toFront();
        });
        /** 根据边关系调整最后的高亮效果 */
        graph.getEdges().forEach(function (edge) {
          const source = edge.getSource();
          const target = edge.getTarget();

          if (source === nodeItem) {
            graph.setItemState(target, 'dark', false);
            graph.setItemState(target, 'highlight', true);
            graph.setItemState(edge, 'highlight', true);
            // edge.toFront();
            nodeItem.getType() === 'node' && nodeItem.toFront();
          } else if (target === nodeItem) {
            graph.setItemState(source, 'dark', false);
            graph.setItemState(source, 'highlight', true);
            graph.setItemState(edge, 'highlight', true);
            // edge.toFront();
          } else {
            graph.setItemState(edge, 'highlight', false);
          }
        });

        graph.setItemState(nodeItem, 'dark', false);
        graph.setItemState(nodeItem, 'highlight', true);
        graph.paint();
        graph.setAutoPaint(true);
        return;
      });
      nextTick(() => {
        addListener(graphRef.value as HTMLElement, onResize);
      });
    };
    /** 窗口宽度变化 */
    function handleResize() {
      if (!graph || graph.get('destroyed') || !graphRef.value) return;
      const { height } = document.querySelector('.resource-graph').getBoundingClientRect();
      const { width } = graphRef.value.getBoundingClientRect();
      tooltipsRef?.value?.hide?.();
      tooltips?.hide?.();
      graph.changeSize(width, height);
      graph.render();
      /** 打开时会触发导致动画消失 */
      if (props.resourceNodeId) {
        const node = graph.findById(props.resourceNodeId);

        node && graph.setItemState(node, 'running', true);
      }
    }
    const onResize = debounce(300, handleResize);
    onMounted(() => {
      init();
    });
    onUnmounted(() => {
      graphRef.value && removeListener(graphRef.value as HTMLElement, onResize);
    });
    const handleException = () => {
      const { type, msg } = exceptionData.value;
      if (!type && !msg) return '';
      return (
        <ExceptionComp
          class='resource-graph-exception'
          errorMsg={msg}
          imgHeight={100}
          isDarkTheme={true}
          isError={type === 'error'}
          title={type === 'noData' ? msg : t('查询异常')}
        />
      );
    };
    const handleCollapseResource = () => {
      emit('collapseResource', true);
    };
    const handleViewService = data => {
      hideToolTips();
      emit('viewService', data);
    };
    return {
      graphRef,
      tooltipsRef,
      tooltipsModel,
      tooltipsEdge,
      tooltipsType,
      loading,
      graph,
      exceptionData,
      hideToolTips,
      handleException,
      handleCollapseResource,
      t,
      handleViewService,
    };
  },
  render() {
    return (
      <div class='resource-graph'>
        <Loading
          class='resource-graph-loading'
          color='#292A2B'
          loading={this.loading}
        >
          <div class='graph-title'>
            <span class='graph-title_label'>{this.t('从属关系')}</span>
            {this.entityName && <span class='graph-title_line' />}
            <span
              key={this.entityName}
              class='graph-title_value'
              v-overflow-tips={{
                text: this.entityName,
              }}
            >
              {this.entityName}
            </span>

            <span onClick={this.handleCollapseResource}>
              <i class='icon-monitor icon-gongneng-shouqi graph-title_icon' />
            </span>
          </div>
          {this.exceptionData.showException ? (
            this.handleException()
          ) : (
            <div
              ref='graphRef'
              class='graph-wrapper'
            />
          )}
        </Loading>
        <div style='display: none'>
          <FailureTopoTooltips
            ref='tooltipsRef'
            edge={this.tooltipsEdge}
            model={this.tooltipsModel}
            showViewResource={false}
            type={this.tooltipsType}
            onHide={this.hideToolTips}
            onViewService={this.handleViewService}
          />
        </div>
      </div>
    );
  },
});

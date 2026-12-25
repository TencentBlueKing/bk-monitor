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
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

/**
 * @file 自定义拓扑节点注册
 * @description 注册 G6 'topo-node'，并提供文本截断工厂与节点动画清理
 */

import { registerNode } from '@antv/g6';

import { checkIsRoot } from '../../utils';
import { getNodeTypeSvg, NODE_TYPE_ICON_FALLBACK_TEXT, NODE_TYPE_SVG } from '../node-type-svg';
import {
  getApmServiceType,
  getNodeAttrs,
  measureTopoText,
  resolveNodeFill,
  TOPO_NODE_FONT,
  truncateText,
} from '../utils';

import type { NodeStyleAttrs, TruncateByTextWidthFn } from '../types/g6';
import type { ITopoNode } from '../types/topo';
import type { IGroup, Item, ModelConfig } from '@antv/g6';

// ============================================================================
// 文本截断工厂函数
// ============================================================================

/**
 * 创建文本截断函数（基于 Canvas 2D context 测量文本宽度）
 * 由调用方注入 Canvas context，返回可复用的截断函数。
 *
 * @param context - Canvas 2D 上下文，通常从 graph.get('canvas').get('context') 获取
 * @returns TruncateByTextWidthFn - 文本截断函数
 */
export function createTruncateByTextWidth(context: CanvasRenderingContext2D): TruncateByTextWidthFn {
  return (text: string, maxWidth = 80) => {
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
}

// ============================================================================
// 动画管理（模块内部变量）
// ============================================================================

/** 模块内部：存储当前活跃的动画实例，用于 setState('running', false) 时批量停止 */
let activeAnimation: { stop?: () => void }[] = [];

/** 清理所有节点动画（组件卸载时调用） */
export function clearActiveAnimations(): void {
  activeAnimation.forEach(animation => {
    animation?.stop?.();
  });
  activeAnimation = [];
}

// ============================================================================
// 自定义节点注册
// ============================================================================

/**
 * 注册自定义拓扑节点 'topo-node'
 *
 * @param truncateByTextWidth - 文本截断函数，由 createTruncateByTextWidth 创建后注入
 *   用于 draw() 中 entity_show_type / entity_name 等动态文本的截断
 *
 * 注意：
 * - 根因标签 "根因" 使用 truncateText + window.i18n.t（与 service-combo.tsx 保持一致）
 * - entity_show_type / entity_name 使用 truncateByTextWidth（基于 Canvas context 测量）
 */
export function registerTopoNode(truncateByTextWidth: TruncateByTextWidthFn): void {
  registerNode('topo-node', {
    afterDraw(cfg: ModelConfig, group: IGroup) {
      // registerNode 回调入参为 ModelConfig，内部断言为业务节点
      const model = cfg as ITopoNode;
      const nodeAttrs: NodeStyleAttrs = getNodeAttrs(model);
      const { entity, alert_all_recorved, is_feedback_root } = model;
      const isRoot = checkIsRoot(entity);
      if (isRoot || is_feedback_root) {
        const rootLabel = truncateText(window.i18n.t('根因'), 80, 14, TOPO_NODE_FONT);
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
          name: 'topo-node-rect',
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
          name: 'topo-node-text',
        });
      }
      if (entity.is_on_alert || alert_all_recorved) {
        const showRoot = isRoot || entity.is_feedback_root || is_feedback_root;
        const badgeOffset = (showRoot ? 28 : 22) - 2;
        group.addShape('circle', {
          zIndex: 10,
          attrs: {
            x: badgeOffset,
            y: -badgeOffset,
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
      // 图标弱化时，角标仍需遮住底层虚线。复用实际形状，避免重复推算根因文字和数字宽度。
      if (typeof model.labelBackground !== 'string') return;
      for (const name of ['topo-node-rect', 'topo-tag-border']) {
        const badge = group.find(child => child.get('name') === name);
        if (!badge) continue;
        group.addShape(name === 'topo-node-rect' ? 'rect' : 'circle', {
          name: 'topo-node-badge-background',
          zIndex: 9,
          capture: false,
          attrs: { ...badge.attr(), fill: model.labelBackground, lineWidth: 0 },
        });
      }
      group.sort();
    },
    draw(cfg: ModelConfig, group: IGroup) {
      // registerNode 回调入参为 ModelConfig，内部断言为业务节点
      const model = cfg as ITopoNode;
      const { entity, aggregated_nodes, anomaly_count, is_feedback_root } = model;
      const nodeAttrs: NodeStyleAttrs = getNodeAttrs(model);
      const isRoot = checkIsRoot(entity);
      const showRoot = isRoot || entity.is_feedback_root || is_feedback_root;
      const isAggregated = (aggregated_nodes?.length ?? 0) > 0;
      const nodeRadius = showRoot ? 28 : 22;
      const iconSize = showRoot ? 36 : 28;
      const nodeShapeWrap = group.addShape('rect', {
        zIndex: 10,
        attrs: {
          x: showRoot ? -36 : -28,
          y: showRoot ? -36 : -32,
          lineWidth: 0,
          cursor: 'pointer',
          width: showRoot ? 72 : 56,
          height: showRoot ? 120 : isAggregated ? 88 : 108,
        },
        draggable: true,
        name: 'topo-node-shape-wrap',
      });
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
        name: 'topo-node-running',
      });
      group.addShape('circle', {
        attrs: {
          cursor: 'pointer',
          r: nodeRadius + 1.5,
          lineWidth: 0,
          stroke: '#232529',
        },
        name: 'topo-node-hover-ring',
      });
      group.addShape('circle', {
        zIndex: 10,
        attrs: {
          cursor: 'pointer',
          r: nodeRadius,
          lineWidth: 0,
          ...nodeAttrs.groupAttrs,
        },
        draggable: true,
        name: 'topo-node-shape',
      });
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
          draggable: true,
          name: 'topo-node-img',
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
          draggable: true,
          name: 'topo-node-img',
        });
      }
      if (isAggregated && !showRoot) {
        const countText = String(aggregated_nodes.length + 1);
        const badgeWidth = Math.max(20, countText.length * 8 + 8);
        const badgeAnomaly = (anomaly_count as number) > 0 || entity.is_anomaly;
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
          name: 'topo-node-rect',
        });
        group.addShape('text', {
          zIndex: 14,
          attrs: {
            x: 0,
            y: nodeRadius,
            textAlign: 'center',
            textBaseline: 'middle',
            cursor: 'pointer',
            text: countText,
            fontSize: 12,
            fontWeight: 700,
            fill: badgeAnomaly ? '#faafaf' : 'rgba(255, 255, 255, 0.78)',
          },
          name: 'topo-node-text',
        });
      }
      const typeText = truncateByTextWidth(entity?.properties?.entity_show_type || entity.entity_type);
      const nameText = isAggregated ? '' : truncateByTextWidth(entity.entity_name);
      const drawLabel = (text: string, y: number, name: string) => {
        if (!text) return;
        const label = group.addShape('text', {
          zIndex: 11,
          attrs: {
            x: 0,
            y,
            textAlign: 'center',
            textBaseline: 'middle',
            cursor: 'pointer',
            text,
            fontSize: 12,
            fontFamily: TOPO_NODE_FONT,
            ...nodeAttrs.textNameAttrs,
          },
          name,
        });
        if (typeof model.labelBackground !== 'string' || !model.labelBackground) return;
        // 按截断后的实际宽度遮住文字下方的线，不扩大节点的交互区域。
        const box = label.getBBox();
        group.addShape('rect', {
          name: 'topo-node-label-background',
          zIndex: 10,
          capture: false,
          attrs: {
            x: box.minX - 2,
            y: box.minY - 1,
            width: box.width + 4,
            height: box.height + 2,
            fill: model.labelBackground,
            lineWidth: 0,
          },
        });
      };
      drawLabel(typeText, showRoot ? 54 : 44, 'topo-node-type-text');
      drawLabel(nameText, showRoot ? 74 : 64, 'topo-node-name-text');
      group.sort();
      return nodeShapeWrap;
    },
    setState(name: string, value: boolean | string, item: Item) {
      const group = item.getContainer();
      const model = item.getModel() as ITopoNode;
      const showRoot = checkIsRoot(model?.entity) || model?.entity?.is_feedback_root || model?.is_feedback_root;
      const nodeRadius = showRoot ? 28 : 22;
      const paintCircleFill = () => {
        const states = item.getStates?.() ?? [];
        const hoverOn = name === 'hover' ? Boolean(value) : states.includes('hover');
        const highlightOn = name === 'highlight' ? Boolean(value) : states.includes('highlight');
        const runningOn = name === 'running' ? Boolean(value) : states.includes('running');
        const shape = group.find(element => element.get('name') === 'topo-node-shape');
        shape?.attr({
          fill: resolveNodeFill(model, hoverOn || highlightOn || runningOn),
          stroke: 'transparent',
          lineWidth: 0,
        });
      };
      const paintFocusRing = (visible: boolean) => {
        const runningShape = group.find(element => element.get('name') === 'topo-node-running');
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
        const hoverRing = group.find(element => element.get('name') === 'topo-node-hover-ring');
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
        if (name === 'running' && !value) {
          activeAnimation.forEach(animation => {
            animation?.stop?.();
          });
          activeAnimation = [];
        }
      } else if (name === 'show-animate') {
        group.attr({
          opacity: 0,
        });
        item.show();
        group.animate(
          {
            opacity: 1,
          },
          {
            duration: 1000,
          }
        );
      } else if (name === 'dark') {
        // 弱化文字和图标时保持底色不透明，避免选中的异常边重新透出。
        for (const child of group.get('children')) {
          const shapeName = child.get('name');
          if (shapeName === 'topo-node-label-background' || shapeName === 'topo-node-badge-background') continue;
          child.attr('opacity', value ? 0.4 : 1);
        }
      }
    },
  });
}

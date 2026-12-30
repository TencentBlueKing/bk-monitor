/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝疆智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝疆智云PaaS平台 (BlueKing PaaS):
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
 * @file 自定义拓扑边注册
 * @description 注册 topo-edge / topo-edge-loop，并管理边流动动画定时器
 */

import { registerEdge } from '@antv/g6';

import { isDirectedEdge } from '../edge-relation';
import { createConnectedParallelCurves } from '../utils';
import { scheduleEdgeAnimation } from './edge-animation';
import { pathToPoints, pointsToPath } from './topo-curves';

import type { IEdge } from '../types/topo';
import type { IGroup, Item, ModelConfig } from '@antv/g6';

/** 边业务字段：registerEdge 回调入参仍用官方 ModelConfig，内部再断言 */
type EdgeBizCfg = IEdge & ModelConfig;

export function updateHighlightPaths(group: IGroup) {
  const children = group.get('children');
  const [left, right, mid] = edgeUtils.highlightPaths(children[0]);
  for (const child of children) {
    const name = child.get('name');
    if (name === 'select-edge-path-left') child.attr('path', left);
    if (name === 'select-edge-path-right') child.attr('path', right);
    if (name === 'select-edge-path-mid') child.attr('path', mid);
  }
}

// ============================================================================
// 边公共工具函数
// ============================================================================

const edgeUtils = {
  highlightPaths(shape: any) {
    const offset = shape.attrs.endArrow ? 6 : 0;
    const path = shape.attrs.path;
    // 复合圆角路径不能只偏移其中的 L 段；沿实际曲线采样后再生成平行高亮线。
    const rounded = path[1]?.[0] === 'L' && path.some(cmd => cmd[0] === 'Q');
    return createConnectedParallelCurves(
      rounded ? pointsToPath(pathToPoints(path)) : path,
      Math.max(shape.attrs.lineWidth - 1, 1),
      offset
    );
  },

  /** 绘制高亮边（选中时显示蓝色平行线） */
  handelCreateHighlightEdge(shape: any, group: IGroup) {
    const [left, right, mid] = edgeUtils.highlightPaths(shape);
    group.addShape('path', {
      attrs: {
        ...shape.attrs,
        stroke: 'rgba(58, 132, 255, 1)',
        endArrow: false,
        lineDash: false,
        lineWidth: 0,
        path: right,
      },
      name: 'select-edge-path-right',
    });
    group.addShape('path', {
      attrs: {
        ...shape.attrs,
        stroke: 'rgba(58, 132, 255, 1)',
        endArrow: false,
        lineDash: false,
        lineWidth: 0,
        path: left,
      },
      name: 'select-edge-path-left',
    });

    group.addShape('path', {
      attrs: {
        ...shape.attrs,
        endArrow: false,
        stroke: 'rgba(58, 132, 255, 1)',
        lineDash: false,
        lineWidth: 0,
        path: mid,
      },
      name: 'select-edge-path-mid',
    });
  },

  /** 同一画布只调度一个虚线时钟。 */
  handleEdgeAnimation(shape: any, cfg: EdgeBizCfg) {
    const { is_anomaly, anomaly_score, events } = cfg;
    if (is_anomaly && events?.[0] && isDirectedEdge(cfg)) {
      shape.attr('lineDash', anomaly_score === 0 ? [6] : [10]);
      scheduleEdgeAnimation(shape, events[0].direction === 'reverse', anomaly_score === 0);
    }
  },

  routePath(cfg: EdgeBizCfg, fallback?: any[]) {
    if (cfg.routePath?.length) return cfg.routePath;
    return cfg.routePoints?.length >= 2 ? pointsToPath(cfg.routePoints) : fallback;
  },

  /** 添加聚合点（聚合边中点显示圆形数字标记） */
  addAggregationMarkers(cfg: EdgeBizCfg, group: IGroup) {
    if (!cfg.aggregated || !cfg.count) return;
    const shape = group.get('children')[0];
    // 获取路径图形的中点坐标
    const midPoint = shape.getPoint(0.5);
    // 在中点增加一个圆形，注意圆形的原点在其左上角
    group.addShape('circle', {
      zIndex: 10,
      name: 'topo-edge-count',
      attrs: {
        cursor: 'pointer',
        r: 10,
        fill: '#212224',
        // 使圆形中心在 midPoint 上
        x: midPoint.x,
        y: midPoint.y,
      },
    });
    group.addShape('text', {
      zIndex: 11,
      attrs: {
        cursor: 'pointer',
        x: midPoint.x,
        y: midPoint.y + 1,
        textAlign: 'center',
        textBaseline: 'middle',
        text: cfg.count,
        fontSize: 12,
        fill: '#fff',
      },
      name: 'topo-node-text',
    });
  },

  /** 处理边状态变化（highlight / dark / show-animate） */
  handleEdgeState(name: string, value: boolean | string, item: Item) {
    const model = item.getModel();
    const group = item.getContainer();
    const shape = group.get('children')[0];
    const { is_anomaly } = model;
    const colors = {
      highlight: is_anomaly ? '#F55555' : '#699DF4',
      dark: is_anomaly ? '#F55555' : '#63656E',
    };
    switch (name) {
      case 'show-animate':
        item.show();
        break;
      case 'highlight':
        if (value) updateHighlightPaths(group);
        // biome-ignore lint/complexity/noForEach: <explanation>
        group.get('children').forEach(shape => {
          const name = shape.get('name');
          if (name?.includes('select-edge-path')) {
            shape.attr('lineWidth', value ? 1 : 0);
          }
        });
        group.attr('opacity', 1);
        if (shape.attrs.endArrow) {
          shape.attr({
            endArrow: {
              opacity: 1,
              ...shape.attrs.endArrow,
              stroke: value ? '#3A84FF' : colors.dark,
            },
          });
        }
        break;
      case 'dark':
        group.attr('opacity', value ? 1 : 0.4);
        break;
    }
  },
};

// ============================================================================
// 边类型注册
// ============================================================================

/** 自定义边类型工厂函数（cfg 保持 G6 ModelConfig，与 registerEdge 签名兼容） */
const createEdgeConfig = () => ({
  afterDraw(cfg: ModelConfig, group: IGroup) {
    const shape = group.get('children')[0];
    // 业务边字段从 ModelConfig 断言读取
    const edgeCfg = cfg as EdgeBizCfg;
    edgeUtils.handleEdgeAnimation(shape, edgeCfg);
    edgeUtils.addAggregationMarkers(edgeCfg, group);
    // 绘制异常选中的高亮边
    edgeUtils.handelCreateHighlightEdge(shape, group);
  },
  setState(name: string, value: boolean | string, item: Item) {
    edgeUtils.handleEdgeState(name, value, item);
  },
  update: undefined,
});

const createPolylineEdgeConfig = () => ({
  draw(cfg: ModelConfig, group: IGroup) {
    const edgeCfg = cfg as EdgeBizCfg;
    const start = (cfg as any).startPoint || { x: 0, y: 0 };
    const end = (cfg as any).endPoint || start;
    const path = edgeUtils.routePath(edgeCfg) || [
      ['M', start.x, start.y],
      ['L', end.x, end.y],
    ];
    return group.addShape('path', {
      attrs: {
        path,
        stroke: edgeCfg.style?.stroke,
        lineWidth: edgeCfg.style?.lineWidth,
        lineDash: edgeCfg.style?.lineDash,
        endArrow: edgeCfg.style?.endArrow,
        cursor: 'pointer',
        lineAppendWidth: 15,
      },
      name: 'edge-shape',
    });
  },
  update(cfg: ModelConfig, item: Item) {
    const group = item.getContainer();
    const shape = group.get('children')[0];
    const edgeCfg = { ...(item.getModel() as EdgeBizCfg), ...(cfg as EdgeBizCfg) };
    const path = edgeUtils.routePath(edgeCfg, shape?.attr?.('path'));
    if (shape && path) {
      shape.attr({
        path,
        stroke: edgeCfg.style?.stroke,
        lineWidth: edgeCfg.style?.lineWidth,
        lineDash:
          edgeCfg.is_anomaly && edgeCfg.events?.[0] && isDirectedEdge(edgeCfg)
            ? [edgeCfg.anomaly_score === 0 ? 6 : 10]
            : edgeCfg.style?.lineDash,
        endArrow: edgeCfg.style?.endArrow,
      });
      if (item.hasState('highlight')) updateHighlightPaths(group);
      const marker = edgeCfg.aggregated && edgeCfg.count ? shape.getPoint(0.5) : null;
      if (!marker) return;
      for (const child of group.get('children')) {
        const name = child.get('name');
        if (name === 'topo-edge-count') child.attr({ x: marker.x, y: marker.y });
        if (name === 'topo-node-text') child.attr({ x: marker.x, y: marker.y + 1, text: edgeCfg.count });
      }
    }
  },
  afterDraw(cfg: ModelConfig, group: IGroup) {
    const shape = group.get('children')[0];
    const edgeCfg = cfg as EdgeBizCfg;
    edgeUtils.handleEdgeAnimation(shape, edgeCfg);
    edgeUtils.addAggregationMarkers(edgeCfg, group);
    edgeUtils.handelCreateHighlightEdge(shape, group);
  },
  setState(name: string, value: boolean | string, item: Item) {
    edgeUtils.handleEdgeState(name, value, item);
  },
});

/**
 * 注册自定义拓扑边
 * 注册 'topo-edge' (直线/贝塞尔/避障折线) 和 'topo-edge-loop' (自环边) 两种边类型
 */
export function registerTopoEdge(): void {
  registerEdge('topo-edge', createPolylineEdgeConfig());
  registerEdge('topo-edge-loop', createEdgeConfig(), 'loop');
}

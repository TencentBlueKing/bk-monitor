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
import { pointsToPath } from '../topo-curves';
import { updateHighlightPaths } from '../topo-edge';
import { directPoints } from '../topo-routing';

import type { NodePose } from '../topo-geometry';
import type { Graph, IGroup, Item } from '@antv/g6';

type CanvasGroup = IGroup & { draw: (context: CanvasRenderingContext2D) => void };
type PreviewLink = { edge: Item; source: string; target: string };

/** 克隆图元在独立画布同步绘制，不触发 G6 主画布的二次帧调度和鼠标命中检测。 */
export function createDragPreview(graph: Graph, moving: Item[], links: PreviewLink[], poses: Map<string, NodePose>) {
  const base = graph.get('canvas').get('el') as HTMLCanvasElement;
  const layer = document.createElement('canvas');
  layer.width = base.width;
  layer.height = base.height;
  Object.assign(layer.style, {
    position: 'absolute',
    pointerEvents: 'none',
    left: `${base.offsetLeft}px`,
    top: `${base.offsetTop}px`,
    width: `${base.clientWidth}px`,
    height: `${base.clientHeight}px`,
  });
  const ctx = layer.getContext('2d')!;
  const ratio = base.width / graph.getWidth();
  const originals: IGroup[] = [];
  const clone = (item: Item) => {
    const group = item.getContainer();
    originals.push(group);
    const copy = group.clone() as CanvasGroup;
    // G6 clone 只复制绘图属性，不复制业务图元名称。
    const children = group.get('children');
    copy.get('children').forEach((shape, index) => {
      shape.set('name', children[index].get('name'));
    });
    return copy;
  };
  const blocks = moving.map(clone);
  const lines = links.map(({ edge, source, target }) => {
    const group = clone(edge);
    const children = group.get('children');
    return {
      group,
      shape: children[0],
      source: poses.get(source)!,
      target: poses.get(target)!,
      highlighted: edge.hasState('highlight'),
      marker: children.find(child => child.get('name') === 'topo-edge-count'),
      text: children.find(child => child.get('name') === 'topo-node-text'),
    };
  });
  const paint = (dx: number, dy: number) => {
    const origin = graph.getCanvasByPoint(0, 0);
    const zoom = graph.getZoom() * ratio;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, layer.width, layer.height);
    ctx.setTransform(zoom, 0, 0, zoom, origin.x * ratio, origin.y * ratio);
    for (const { group, shape, source, target, highlighted, marker, text } of lines) {
      const points = directPoints(source, target);
      shape.attr('path', pointsToPath(points));
      if (highlighted) updateHighlightPaths(group);
      if (marker || text) {
        const x = (points[0].x + points[1].x) / 2;
        const y = (points[0].y + points[1].y) / 2;
        marker?.attr({ x, y });
        text?.attr({ x, y: y + 1 });
      }
      group.draw(ctx);
    }
    ctx.translate(dx, dy);
    for (const group of blocks) group.draw(ctx);
  };
  paint(0, 0);
  base.after(layer);
  for (const group of originals) group.hide();
  graph.paint();
  return {
    paint,
    dispose() {
      for (const group of originals) {
        if (!group.destroyed) group.show();
      }
      for (const group of blocks) group.destroy();
      for (const line of lines) line.group.destroy();
      if (graph.destroyed) layer.remove();
      else {
        graph.paint();
        // 主画布异步绘制，等同一帧完成回填再移除预览，避免松手空白一帧。
        requestAnimationFrame(() => layer.remove());
      }
    },
  };
}

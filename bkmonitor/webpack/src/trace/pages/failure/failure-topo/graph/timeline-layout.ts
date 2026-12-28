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
import { topologyEdgeId } from '../snapshot-analysis';

import type { IEdge, ITopoData } from '../types/topo';
import type { Graph } from '@antv/g6';

type Geometry = Record<string, any>;

const position = ({ x, y, bounds }: Geometry) => ({ x, y, bounds });
const box = ({ x, y, width, height }: Geometry) => ({ x, y, width, height });
const path = ({ controlPoints, routePath, routePoints, sourceSide, targetSide }: Geometry) => ({
  controlPoints,
  routePath: routePath ?? null,
  routePoints,
  sourceSide,
  targetSide,
});

/** 在同一批 G6 图元上交换几何。离开当前模式时才取快照，包含用户最后一次拖动的落点与路线。 */
export function createTimelineLayout(graph: Graph, latest: ITopoData) {
  const nodes = new Map(latest.nodes.map(node => [String(node.id), position(node)]));
  const combos = new Map(latest.combos.map(combo => [String(combo.id), box(combo)]));
  const routes = new Map(latest.edges.map(edge => [topologyEdgeId(edge), path(edge)]));
  let showingLatest = false;
  return (useLatest: boolean) => {
    if (graph.destroyed || showingLatest === useLatest) return;
    showingLatest = useLatest;
    // 直接改平移矩阵，不让 G6 根据父框的位移递归挪动后代，尤其是隐藏的历史节点。
    for (const [id, next] of combos) {
      const item = graph.findById(id);
      if (!item) continue;
      const previous = box(item.getModel());
      combos.set(id, previous);
      const { x, y, width, height } = next;
      item.updatePosition({ x, y });
      if (width !== previous.width || height !== previous.height) {
        graph.updateItem(item, { width, height, size: [width, height], fixSize: [width, height], animate: false });
      }
    }
    for (const [id, next] of nodes) {
      const item = graph.findById(id);
      if (!item) continue;
      const model = item.getModel();
      nodes.set(id, position(model));
      item.updatePosition({ x: next.x, y: next.y });
      model.bounds = next.bounds;
    }
    for (const edge of graph.getEdges()) {
      const model = edge.getModel() as IEdge;
      const id = topologyEdgeId(model);
      const next = routes.get(id);
      if (!next) continue;
      routes.set(id, path(model));
      if (model.source === model.target) edge.refresh('move');
      else graph.updateItem(edge, next);
    }
  };
}

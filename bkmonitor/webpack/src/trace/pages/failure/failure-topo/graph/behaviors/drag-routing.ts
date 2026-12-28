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
import { topologyEdgeId } from '../../snapshot-analysis';
import { type ComboBox, type NodePose, comboPadding, measureNodeBox, nodeBoundsFromPose } from '../topo-geometry';
import { type EdgeRoute, directRoute, rerouteMovedEdges } from '../topo-routing';

import type { IEdge, ITopoCombo, ITopoNode } from '../../types/topo';
import type { Graph } from '@antv/g6';

export function collectCombos(graph: Graph) {
  const combos = new Map<string, ComboBox>();
  for (const combo of graph.getCombos()) {
    if (!combo.isVisible()) continue;
    const model = combo.getModel() as ITopoCombo;
    const padding = comboPadding(model);
    const width = Number(model.width ?? 0);
    const height = Number(model.height ?? 0);
    const left = Number(model.x ?? 0) - width / 2;
    const top = Number(model.y ?? 0) - height / 2;
    combos.set(String(model.id), {
      height,
      id: String(model.id),
      inner: {
        bottom: top + height - padding.bottom,
        left: left + padding.left,
        right: left + width - padding.right,
        top: top + padding.top,
      },
      left,
      parentId: model.parentId ? String(model.parentId) : null,
      title: { bottom: top + 24, left, right: left + width, top },
      top,
      width,
    });
  }
  return combos;
}

export function collectDragEdges(graph: Graph, movedIds: Set<string>, poses: Map<string, NodePose>) {
  const edges = graph
    .getEdges()
    .filter(edge => edge.isVisible())
    .map(edge => {
      const model = edge.getModel() as IEdge;
      return {
        edge,
        id: topologyEdgeId(model),
        route: model.routePoints
          ? ({
              path: model.routePath,
              points: model.routePoints,
              sourceSide: model.sourceSide,
              targetSide: model.targetSide,
            } satisfies EdgeRoute)
          : undefined,
        source: String(model.source),
        target: String(model.target),
      };
    });
  const loops = edges.filter(e => movedIds.has(e.source) && e.source === e.target);
  const incident = edges.filter(
    e =>
      e.source !== e.target &&
      poses.has(e.source) &&
      poses.has(e.target) &&
      (movedIds.has(e.source) || movedIds.has(e.target))
  );
  return { edges, loops, incident };
}

export function collectPoses(graph: Graph) {
  const poses = new Map<string, NodePose>();
  for (const node of graph.getNodes()) {
    if (!node.isVisible()) continue;
    const model = node.getModel() as ITopoNode;
    const box = (model.layoutBox as NodePose['box']) || measureNodeBox(model);
    const x = Number(model.x ?? 0);
    const y = Number(model.y ?? 0);
    poses.set(String(model.id), {
      bounds: nodeBoundsFromPose(x, y, box),
      box,
      id: String(model.id),
      parentId: String(model.comboId ?? ''),
      x,
      y,
    });
  }
  return poses;
}

/** 松手和跨帧补线使用相同的避障、直连降级和自环刷新逻辑。 */
export function refreshDragRoutes(
  graph: Graph,
  movedIds: Set<string>,
  poses = collectPoses(graph),
  { edges, loops, incident } = collectDragEdges(graph, movedIds, poses),
  combos = collectCombos(graph)
) {
  for (const { edge } of loops) edge.refresh('move');
  let routes: Map<string, EdgeRoute>;
  try {
    routes = rerouteMovedEdges(edges, poses, combos, movedIds);
  } catch {
    routes = new Map(incident.map(e => [e.id, directRoute(poses.get(e.source)!, poses.get(e.target)!)]));
  }
  for (const entry of edges) {
    const route = routes.get(entry.id);
    if (!route || route === entry.route) continue;
    graph.updateItem(entry.edge, {
      controlPoints: route.path ? [] : route.points.slice(1, -1),
      routePath: route.path ?? null,
      routePoints: route.points,
      sourceSide: route.sourceSide,
      targetSide: route.targetSide,
    });
  }
}

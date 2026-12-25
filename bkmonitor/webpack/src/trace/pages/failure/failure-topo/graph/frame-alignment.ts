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
import { refreshDragRoutes } from './behaviors/drag-routing';
import { type RoutePath, pathToPoints } from './topo-curves';
import { ROUTE_INSET } from './topo-routing';
import { frameEdges, frameNodes } from './topology-history';

import type { DiffItem } from '../types/g6';
import type { IEdge, ITopoCombo, ITopoNode } from '../types/topo';
import type { Point, Rect } from './topo-geometry';
import type { Graph, Item } from '@antv/g6';

type FrameOffset = { dx: number; max: number; min: number };

const motions = new WeakMap<Graph, () => void>();

export function createFrameAlignment(graph: Graph, frames: DiffItem[]) {
  const plans = planOffsets(graph, frames);
  const pendingEdges = new Map<Item, string>();
  let showingLatest = false;
  let alignedIndex = -1;
  let previous = 0;
  const restore: Array<() => void> = [];
  return {
    markMoved(movedIds: Set<string>) {
      // 最新布局的拖拽由 timeline-layout 独立保存，不影响历史帧。
      if (showingLatest) return;
      plans.length = 0;
      // 锁定手动落点所在帧的偏移，避免 resize 再次居中抵消拖动。其他帧在补线后重新计算。
      if (alignedIndex >= 0) plans[alignedIndex] = { dx: previous, min: previous, max: previous };
      for (const edge of graph.getEdges()) {
        if (edge.isVisible()) continue;
        const model = edge.getModel() as IEdge;
        const source = String(model.source);
        const target = String(model.target);
        if (movedIds.has(source)) pendingEdges.set(edge, source);
        else if (movedIds.has(target)) pendingEdges.set(edge, target);
      }
    },
    reset(latest: boolean) {
      stopFrameMotion(graph);
      for (const undo of restore) undo();
      restore.length = 0;
      showingLatest = latest;
      if (latest) previous = 0;
    },
    align(index: number, playing: boolean) {
      if (!frames[index]) return;
      // 显隐已切换、尚未叠加本帧 dx，此时两端处于同一套历史坐标。
      if (pendingEdges.size) {
        const movedIds = new Set<string>();
        for (const [edge, id] of pendingEdges) {
          if (!edge.isVisible()) continue;
          movedIds.add(id);
          pendingEdges.delete(edge);
        }
        if (movedIds.size) refreshDragRoutes(graph, movedIds);
      }
      plans[index] ??= planOffsets(graph, [frames[index]])[0];
      const plan = plans[index];
      if (!plan) return;
      alignedIndex = index;
      const { dx, min, max } = plan;
      const from = Math.max(min, Math.min(max, previous)) - dx;
      previous = dx;
      if (!dx && (!playing || !from)) return;
      const items: Item[] = [];
      for (const item of [...graph.getCombos(), ...graph.getNodes()]) {
        if (!item.isVisible()) continue;
        const model = item.getModel();
        if (!model.parentId && !model.comboId) continue;
        items.push(item);
        if (!dx) continue;
        const { x, y } = model;
        const bounds = model.bounds as Rect;
        item.updatePosition({ x: x + dx, y });
        if (bounds) model.bounds = { ...bounds, left: bounds.left + dx, right: bounds.right + dx };
        restore.push(() => {
          if (item.destroyed) return;
          const current = item.getModel();
          item.updatePosition({ x: Number(current.x) - dx, y: Number(current.y) });
          const currentBounds = current.bounds as Rect | undefined;
          if (currentBounds) {
            current.bounds = {
              ...currentBounds,
              left: currentBounds.left - dx,
              right: currentBounds.right - dx,
            };
          }
        });
      }
      const shift = (p: Point) => ({ x: p.x + dx, y: p.y });
      for (const edge of graph.getEdges()) {
        if (!edge.isVisible()) continue;
        items.push(edge);
        if (!dx) continue;
        const { source, target, routePath, routePoints, controlPoints } = edge.getModel() as IEdge;
        if (source === target) {
          edge.refresh('move');
          restore.push(() => {
            if (!edge.destroyed) edge.refresh('move');
          });
          continue;
        }
        if (!routePoints) continue;
        const path = (routePath as RoutePath | undefined)?.map(cmd =>
          cmd.map((value, i) => (i % 2 ? Number(value) + dx : value))
        );
        graph.updateItem(edge, {
          routePath: path ?? null,
          routePoints: path ? pathToPoints(path) : routePoints.map(shift),
          controlPoints: controlPoints?.map(shift) ?? [],
        });
        restore.push(() => {
          if (graph.destroyed || edge.destroyed) return;
          const current = edge.getModel() as IEdge;
          const unshift = (p: Point) => ({ x: p.x - dx, y: p.y });
          const currentPath = (current.routePath as RoutePath | undefined)?.map(cmd =>
            cmd.map((value, i) => (i % 2 ? Number(value) - dx : value))
          );
          graph.updateItem(edge, {
            routePath: currentPath ?? current.routePath ?? null,
            routePoints: currentPath ? pathToPoints(currentPath) : current.routePoints?.map(unshift),
            controlPoints: current.controlPoints?.map(unshift) ?? [],
          });
        });
      }
      if (playing) animateOffset(graph, items, from);
    },
  };
}

export function stopFrameMotion(graph: Graph) {
  motions.get(graph)?.();
}

/** 目标坐标立即生效，过渡仅临时改变图元矩阵；中断时同步收尾，不累积浮点位移。 */
function animateOffset(graph: Graph, items: Item[], from: number) {
  if (Math.abs(from) < 1 || typeof requestAnimationFrame !== 'function') return;
  const groups = items.map(item => {
    const group = item.getContainer();
    return { group, matrix: group.getMatrix()?.slice() ?? [1, 0, 0, 0, 1, 0, 0, 0, 1] };
  });
  const start = performance.now();
  let raf: number;
  const draw = (dx: number) => {
    for (const { group, matrix } of groups) {
      if (group.destroyed) continue;
      const next = matrix.slice();
      next[6] += dx;
      group.setMatrix(next);
    }
  };
  const finish = () => {
    cancelAnimationFrame(raf);
    motions.delete(graph);
    if (!graph.destroyed) draw(0);
  };
  const step = () => {
    const t = (performance.now() - start) / 160;
    if (graph.destroyed || t >= 1) return finish();
    draw(from * (1 - t) ** 3);
    raf = requestAnimationFrame(step);
  };
  motions.set(graph, finish);
  step();
}

/** 每帧只求一个平移量，不改变节点间距、跨层对齐或子框归属。 */
function planOffsets(graph: Graph, frames: DiffItem[]): FrameOffset[] {
  const combos = graph.getCombos().map(item => item.getModel() as ITopoCombo);
  const parents = new Map(combos.map(box => [String(box.id), box]));
  const nodes = new Map(graph.getNodes().map(item => [String(item.getModel().id), item.getModel() as ITopoNode]));
  const edges = new Map(
    graph.getEdges().map(item => {
      const edge = item.getModel() as IEdge;
      return [topologyEdgeId(edge), edge] as const;
    })
  );
  const root = combos.find(box => !box.parentId);
  if (!root) return [];
  const left = root.x - Number(root.width) / 2;
  const right = left + Number(root.width);
  const headers = combos.filter(box => !box.parentId).map(box => box.y - Number(box.height) / 2);
  return frames.map(frame => {
    let min = -Infinity;
    let max = Infinity;
    let start = Infinity;
    let end = -Infinity;
    const constrain = (a: number, b: number, inset: number) => {
      min = Math.max(min, left + inset - a);
      max = Math.min(max, right - inset - b);
    };
    for (const [id, state] of frameNodes(frame)) {
      if (state.is_deleted) continue;
      const node = nodes.get(String(id));
      if (!node?.bounds) continue;
      const bounds = node.bounds as Rect;
      start = Math.min(start, bounds.left);
      end = Math.max(end, bounds.right);
      constrain(bounds.left, bounds.right, 24);
      let parent = parents.get(String(node.comboId));
      while (parent?.parentId) {
        constrain(parent.x - Number(parent.width) / 2, parent.x + Number(parent.width) / 2, 24);
        parent = parents.get(String(parent.parentId));
      }
    }
    for (const link of frameEdges(frame)) {
      const points: Point[] = edges.get(topologyEdgeId(link))?.routePoints ?? [];
      for (const [i, p] of points.entries()) {
        constrain(p.x, p.x, ROUTE_INSET);
        if (!i) continue;
        const a = points[i - 1];
        // 根框标题不跟随内容移动，限制穿过标题高度区间的线段向左平移的距离。
        for (const y of headers) {
          if (Math.max(a.y, p.y) < y - 2 || Math.min(a.y, p.y) > y + 26) continue;
          const at = (h: number) => a.x + (p.x - a.x) * Math.max(0, Math.min(1, (h - a.y) / (p.y - a.y)));
          const x = a.y === p.y ? Math.min(a.x, p.x) : Math.min(at(y - 2), at(y + 26));
          min = Math.max(min, Math.min(0, left + 99 - x));
        }
      }
    }
    if (!Number.isFinite(start) || min > max) return { dx: 0, min: 0, max: 0 };
    const dx = Math.max(min, Math.min(max, root.x - (start + end) / 2));
    return { dx: Math.abs(dx) < 0.5 ? 0 : dx, min, max };
  });
}
